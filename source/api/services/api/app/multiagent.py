"""The only Harness data capability is scoped to one authorized request."""
import asyncio
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
import secrets
import subprocess
import time
from tempfile import TemporaryDirectory
from typing import Annotated

import anyio
from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from app.auth import identity
from app.db import SessionLocal, get_session
from app.errors import AppError
from app.harness_access import TurnBinding, scope_changed
from app.multiagent_tools import ARGUMENTS, agent_result, authorized_agents, execute_tool, read_agent_run
from app.rbac import RUN_PERMISSIONS, audit, require_any_permission

ROOT = Path(__file__).resolve().parents[5]
BRIDGE = ROOT / "harness"
NODE = BRIDGE / "node_modules/node-win-x64/bin/node.exe"
PORT = 8263
ACTIVE = asyncio.Semaphore(2)
MAX_CALLS = 12
router = APIRouter()


class Task(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    message: str = Field(min_length=1, max_length=3000)
    recent_questions: list[Annotated[str, Field(min_length=1, max_length=1000)]] = Field(default_factory=list, max_length=3)


def configuration():
    if os.environ.get("ZHANGPU_HARNESS_MODE") == "fixture":
        return "fixture", "zhangpu-fixture", "local-fixture-only", f"http://127.0.0.1:{PORT}"
    if os.environ.get("ZHANGPU_HARNESS_MODE") == "deepseek":
        key = os.environ.get("ZHANGPU_HARNESS_DEEPSEEK_KEY")
        if key:
            return "deepseek", os.environ.get("ZHANGPU_HARNESS_MODEL", "deepseek-v4-flash"), key, "https://api.deepseek.com"
    raise AppError("HARNESS_UNAVAILABLE", "Yai 主智能体尚未配置模型", 503)


def frame(payload):
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"


def record(context, run_id, action, details):
    with SessionLocal.begin() as session:
        audit(session, context, action, "harness_task", run_id, details)


async def execute(task, context, model_config, run_id, binding):
    mode, model, key, endpoint = model_config
    if ACTIVE.locked():
        yield frame({"event": "error", "message": "主智能体当前繁忙，请稍后再试。"})
        return
    async with ACTIVE:
        sources = {}
        calls = 0
        capability = secrets.token_hex(32)
        sockets = set()
        pending = set()
        children_completed = set()
        finished = False
        agent_calls = set()
        evidence = []
        delegated_runs = set()

        async def verify_evidence(session, caller):
            try:
                for name, args, digest in evidence:
                    current, _ = await execute_tool(name, args, caller, session)
                    if hashlib.sha256(frame(current)).digest() != digest:
                        raise scope_changed()
                for delegated_run in delegated_runs:
                    read_agent_run(session, caller, delegated_run)
            except AppError as error:
                raise scope_changed() from error

        async def use_tool(reader, writer):
            nonlocal calls
            current = asyncio.current_task()
            pending.add(current)
            sockets.add(writer)
            try:
                async with asyncio.timeout(70):
                    packet = json.loads(await asyncio.wait_for(reader.readline(), 3))
                    if not isinstance(packet, dict) or not hmac.compare_digest(str(packet.get("token", "")), capability):
                        return
                    name = packet.get("name")
                    args = packet.get("args")
                    if calls >= MAX_CALLS or not isinstance(name, str) or name not in ARGUMENTS or not isinstance(args, dict):
                        writer.write(frame({"error": "工具调用未获授权或次数已达上限"}))
                    else:
                        calls += 1
                        try:
                            with SessionLocal() as session:
                                caller = binding.resolve(session)
                                if name == "run_agent":
                                    await verify_evidence(session, caller)
                                    agent_id = args.get("agent_id")
                                    if not isinstance(agent_id, str) or agent_id in agent_calls or len(agent_calls) >= 2:
                                        raise AppError("RUN_LIMIT", "本轮智能体调用已达上限", 429)
                                    agent_calls.add(agent_id)
                                value, refs = await execute_tool(name, args, caller, session, binding=binding)
                                if len(frame(value)) > 24000:
                                    raise AppError("RESULT_TOO_LARGE", "工具结果过大，请缩小查询范围", 422)
                                audit(session, caller, "harness.tool", "harness_task", run_id, {
                                    "tool": name, "sources": [ref["ref"] for ref in refs],
                                })
                                session.commit()
                            if name == "run_agent":
                                delegated_runs.add(value["run_id"])
                                value = await agent_result(value, binding)
                            with SessionLocal() as session:
                                binding.resolve(session)
                            if name != "run_agent":
                                evidence.append((name, args, hashlib.sha256(frame(value)).digest()))
                            sources.update((ref["ref"], ref) for ref in refs)
                        except AppError as exc:
                            record(context, run_id, "harness.tool_denied", {"tool": name, "code": exc.code})
                            message = exc.message if exc.code in {"RESULT_TOO_LARGE", "HARNESS_SOURCE_UNGOVERNED"} else "资料未授权、不可用或参数有误"
                            writer.write(frame({"error": message}))
                        else:
                            writer.write(frame({"value": value}))
                    await writer.drain()
            except (ValueError, OSError, TimeoutError):
                pass
            finally:
                writer.close()
                sockets.discard(writer)
                pending.discard(current)

        yield frame({"event": "start", "run_id": run_id, "mode": mode})
        next_heartbeat = time.monotonic() + 5
        process = None
        server = None
        work = ROOT / "runtime" / "harness-tasks"
        work.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="turn-", dir=work) as temporary:
            try:
                with SessionLocal() as session:
                    binding.resolve(session)
                server = await asyncio.start_server(use_tool, "127.0.0.1", 0, limit=8192)
                env = {
                    name: os.environ[name] for name in ("SystemRoot", "WINDIR", "PATH", "PATHEXT", "COMSPEC")
                    if name in os.environ
                }
                env.update({
                    "DSH_HOME": temporary, "HOME": temporary, "USERPROFILE": temporary,
                    "TEMP": temporary, "TMP": temporary, "ZHANGPU_MODEL": model,
                    "ZHANGPU_MODEL_KEY": key, "ZHANGPU_MODEL_URL": endpoint,
                    "ZHANGPU_TOOL_PORT": str(server.sockets[0].getsockname()[1]), "ZHANGPU_TOOL_TOKEN": capability,
                    "OTEL_SDK_DISABLED": "true",
                })
                async with asyncio.timeout(100):
                    process = await asyncio.create_subprocess_exec(
                        str(NODE), str(BRIDGE / "run.mjs"), cwd=temporary, env=env,
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                    )
                    process.stdin.write(frame({
                        "message": task.message, "recent_questions": task.recent_questions,
                    }))
                    await process.stdin.drain()
                    process.stdin.close()
                    while True:
                        try:
                            line = await asyncio.wait_for(process.stdout.readline(), 0.5)
                        except TimeoutError:
                            with SessionLocal() as session:
                                binding.resolve(session)
                            if time.monotonic() >= next_heartbeat:
                                yield frame({"event": "heartbeat"})
                                next_heartbeat = time.monotonic() + 5
                            continue
                        if not line:
                            break
                        event = json.loads(line)
                        kind = event["event"]
                        with SessionLocal() as session:
                            binding.resolve(session)
                        if kind == "tool":
                            yield frame({"event": kind, "tool": event["tool"]})
                        elif kind in ("child_start", "child_done"):
                            child = event["child_id"]
                            if kind == "child_done":
                                children_completed.add(child)
                            yield frame({"event": kind, "child_id": child, "role": event["role"]})
                        elif kind == "answer":
                            answer = str(event["text"]).strip()
                            if not answer:
                                raise ValueError("incomplete workflow")
                            with SessionLocal.begin() as session:
                                caller = binding.resolve(session)
                                await verify_evidence(session, caller)
                                binding.resolve(session)
                                audit(session, caller, "harness.completed", "harness_task", run_id, {
                                    "children": sorted(children_completed), "sources": list(sources), "mode": mode,
                                })
                            finished = True
                            yield frame({"event": "answer", "text": answer[:12000], "sources": list(sources.values())})
                        else:
                            raise ValueError("runtime failure")
                    await process.wait()
                    if not finished:
                        raise ValueError("missing response")
            except (OSError, ValueError, KeyError, TimeoutError, AppError) as error:
                if not finished:
                    if isinstance(error, AppError) and error.code == "HARNESS_SCOPE_CHANGED":
                        record(context, run_id, "harness.scope_changed", {"mode": mode})
                        yield frame({"event": "error", "code": error.code, "message": error.message})
                    else:
                        logging.getLogger(__name__).warning(
                            "Harness turn %s failed (%s)", run_id, type(error).__name__,
                        )
                        record(context, run_id, "harness.failed", {"mode": mode})
                        yield frame({"event": "error", "message": "主智能体本次未能完成请求，请稍后重试。"})
            finally:
                with anyio.CancelScope(shield=True):
                    if server:
                        server.close()
                        await server.wait_closed()
                    for writer in list(sockets):
                        writer.close()
                    for job in list(pending):
                        job.cancel()
                    await asyncio.gather(*pending, return_exceptions=True)
                    if process and process.returncode is None:
                        try:
                            await asyncio.wait_for(process.communicate(), 10)
                        except TimeoutError:
                            if process.returncode is None:
                                process.kill()
                            await process.wait()


@router.get("/multiagent/status")
def status(request: Request, session=Depends(get_session)):
    binding = TurnBinding.bind(identity(request), session)
    mode = os.environ.get("ZHANGPU_HARNESS_MODE", "unconfigured")
    return {"mode": mode, "scope_epoch": binding.digest, "available": NODE.is_file() and (
        mode == "fixture" or (mode == "deepseek" and bool(os.environ.get("ZHANGPU_HARNESS_DEEPSEEK_KEY")))
    )}


@router.get("/multiagent/agents")
def agents(request: Request, session=Depends(get_session)):
    context = identity(request)
    require_any_permission(context, session, RUN_PERMISSIONS)
    return {"items": authorized_agents(session, context)}


@router.post("/multiagent/tasks")
def start(task: Task, request: Request, session=Depends(get_session)):
    context = identity(request)
    config = configuration()
    if not NODE.is_file():
        raise AppError("HARNESS_UNAVAILABLE", "DeepSeek Harness 运行时尚未安装", 503)
    binding = TurnBinding.bind(context, session)
    run_id = secrets.token_hex(12)
    audit(session, context, "harness.requested", "harness_task", run_id, {
        "mode": config[0],
    })
    return StreamingResponse(execute(task, context, config, run_id, binding),
                             media_type="application/x-ndjson", headers={"X-Accel-Buffering": "no"})

