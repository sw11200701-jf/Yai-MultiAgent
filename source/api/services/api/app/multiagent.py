"""The only Harness data capability is scoped to one authorized request."""
import asyncio
from contextlib import ExitStack
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import subprocess
import time
from tempfile import TemporaryDirectory
from typing import Annotated

import anyio
from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from app.auth import identity
from app.db import SessionLocal, get_session
from app.db import save_resource
from app.plugins.harness_extensions import rows as personal_rows
from app.plugins.native_install import pinned_patches
from app.model_catalog.service import resolve_runtime_model, usable_catalog
from app.errors import AppError
from app.harness_access import TurnBinding, scope_changed
from app.harness_runtime import BRIDGE, node_executable, runtime_ready
from app.multiagent_projects import ProjectTurn, TOOLS as PROJECT_TOOLS, reusable_request, reuse_requested, run_forbidden
from app.answer_checks import comparison_notes
from app.multiagent_tools import (ARGUMENTS, TableBindings, agent_result, authorized_agents, execute_tool,
                                  project_answer, read_agent_run)
from app.plugins.harness_extension_turn import ExtensionTurn, MODELS as EXTENSIONS, router as confirmations
from app.rbac import RUN_PERMISSIONS, audit, require_any_permission

PORT = 8263
# Harness speaks the Messages protocol. Workflow nodes still use the
# catalog's OpenAI-compatible base URL, not this Messages root.
MESSAGES_ROOT = "https://api.deepseek.com/anthropic"
DEFAULT_DEEPSEEK = "deepseek-flash"
ACTIVE = asyncio.Semaphore(2)
MAX_CALLS = 12
router = APIRouter()
router.include_router(confirmations)


class Task(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    message: str = Field(min_length=1, max_length=3000)
    recent_questions: list[Annotated[str, Field(min_length=1, max_length=1000)]] = Field(default_factory=list, max_length=3)


class HarnessSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model_id: str | None = Field(max_length=160)


class ToolModelSetup(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_id: str = Field(min_length=1, max_length=160)
    version: str = Field(min_length=1, max_length=160)
    confirm_workspace_use: StrictBool


def selected_model(context, session):
    preferences = personal_rows("harness_model_selection", context, session, context.actor_id)
    return preferences[0].get("model_id") if preferences else None


def _official_model(config):
    return (config.base_url.rstrip("/") in {"https://api.deepseek.com", "https://api.deepseek.com/v1"}
            and bool(config.secret_ref))


def compatible(config):
    return _official_model(config) and bool(config.capabilities.get("tools"))


def _setup_sources(context, session, candidates):
    """Only already public, usable models on the administrator's own public provider."""
    from app.model_catalog import service as catalog
    if not candidates or context.role != "super_admin" or context.principal_type != "human":
        return []
    providers = {row.resource_id for row, value in catalog.catalog_rows(session, context, catalog.PROVIDER)
                 if row.owner_id == context.operator_id and value.get("visibility") == "public"
                 and value.get("approved") and value.get("enabled") and value.get("auth_type") == "api_key"}
    sources = {}
    for row, value in catalog.catalog_rows(session, context, catalog.MODEL):
        item = candidates.get(row.resource_id)
        if (item and row.owner_id == context.operator_id and value.get("visibility") == "public"
                and value.get("approved") and value.get("enabled") and value.get("purpose", "chat") == "chat"
                and value["provider_id"] in providers):
            sources.setdefault(value["provider_id"], {
                "id": item["id"], "name": item["name"], "platform": item["provider_name"],
                "version": item["config_version"],
            })
    return list(sources.values())


def _catalog_choices(context, session):
    options, candidates = [], {}
    identical_routes, general = set(), []
    for item in usable_catalog(session, context)["items"]:
        config = resolve_runtime_model(item["id"], context=context, session=session)
        if compatible(config):
            # Keep duplicate direct-answer profiles available for explicit
            # selection without making the general model ambiguous.
            identical_routes.add((config.base_url.rstrip("/"), config.model, config.secret_ref))
            if (config.capabilities.get("reasoning_profile") or {}).get("mode") != "disabled":
                general.append(item["id"])
            options.append({"id": item["id"], "name": item["name"], "platform": item["provider_name"]})
        elif item["source"] == "managed" and config.model == DEFAULT_DEEPSEEK and _official_model(config):
            candidates[item["id"]] = item
    if len(options) > 1 and len(identical_routes) == 1 and len(general) == 1:
        for option in options:
            if option["id"] == general[0]:
                option["preferred"] = True
    return options, candidates


def _default_route(options):
    # An explicit installation mode must never silently change provider or start billing.
    mode = os.environ.get("ZHANGPU_HARNESS_MODE", "catalog")
    if mode in {"fixture", "deepseek"}:
        return mode, None
    if mode in {"catalog", "unconfigured", ""}:
        preferred = [option["id"] for option in options if option.get("preferred")]
        return "catalog", options[0]["id"] if len(options) == 1 else preferred[0] if len(preferred) == 1 else None
    return "unconfigured", None


def model_route(context, session):
    """Resolve once per turn. Invalid personal selections never fall through to another key."""
    selection = selected_model(context, session)
    if selection:
        return "catalog", selection, None
    mode, _ = _default_route([])
    if mode != "catalog":
        return mode, None, None if mode in {"fixture", "deepseek"} else "model"
    options, candidates = _catalog_choices(context, session)
    _, automatic = _default_route(options)
    if automatic:
        return mode, automatic, None
    return mode, None, "choose" if options else ("tools" if candidates else "model")


@router.get("/multiagent/model")
def model_choices(request: Request, session=Depends(get_session)):
    context = identity(request)
    TurnBinding.bind(context, session)
    options, candidates = _catalog_choices(context, session)
    selection = selected_model(context, session)
    mode, automatic = _default_route(options)
    result = {"model_id": selection, "options": options, "default_mode": mode, "automatic_model_id": automatic}
    if not options:
        sources = _setup_sources(context, session, candidates)
        if sources:
            result["setup"] = sources
    return result


@router.put("/multiagent/model")
def choose_model(body: HarnessSelection, request: Request, session=Depends(get_session)):
    context = identity(request)
    TurnBinding.bind(context, session)
    if body.model_id is not None and not compatible(resolve_runtime_model(body.model_id, context=context, session=session)):
        raise AppError("MODEL_NOT_AVAILABLE", "请选择已授权、支持工具调用的 DeepSeek 官方模型", 422)
    save_resource(session, "harness_model_selection", context.actor_id, {"model_id": body.model_id}, context)
    audit(session, context, "harness.model.selected", "harness_model_selection", context.actor_id, {"model_id": body.model_id})
    return {"model_id": body.model_id}


@router.post("/multiagent/model/setup")
def setup_tool_model(body: ToolModelSetup, request: Request, session=Depends(get_session)):
    """Create a separate tool profile and save the caller's selection in one transaction."""
    from app.model_catalog import service as catalog
    from app.model_catalog.schemas import ModelWrite
    from app.platform_api import write_lock

    context = identity(request)
    if context.role != "super_admin" or context.principal_type != "human":
        raise AppError("FORBIDDEN", "请联系平台管理员配置主智能体模型", 403)
    if not body.confirm_workspace_use:
        raise AppError("INVALID_INPUT", "请先确认新模型在本空间公开", 422)
    write_lock(session)
    choices = model_choices(request, session)
    if not any(x["id"] == body.source_id and x["version"] == body.version for x in choices.get("setup", ())):
        raise AppError("MODEL_VERSION_CHANGED", "可用模型已变化，请刷新后选择已有的工具模型", 409)
    _, source = catalog.managed_row(session, context, catalog.MODEL, body.source_id, write=True)
    # Do not edit the source or carry its reasoning profile into the tools adapter.
    new_model = catalog.create_model(session, context, source["provider_id"], ModelWrite(
        name="DeepSeek Flash · 主智能体", model_name=DEFAULT_DEEPSEEK, visibility="public",
        context_window=source["context_window"], max_output_tokens=source["max_output_tokens"],
        capabilities={"tools": True},
    ), commit=False)
    choose_model(HarnessSelection(model_id=new_model["id"]), request, session)
    return model_choices(request, session)


def _credential(config):
    from app.secrets import read_secret
    from cryptography.fernet import InvalidToken
    try:
        key = read_secret(config.secret_ref)
    except (OSError, ValueError, InvalidToken) as exc:
        raise AppError("MODEL_CREDENTIAL_UNAVAILABLE", "暂时无法读取平台密钥，请管理员检查密钥存储", 503) from exc
    if not key:
        raise AppError("MODEL_CREDENTIAL_MISSING", "请在模型管理中更新平台密钥", 409)
    return key


def configuration(context, session, route=None):
    mode, selection, reason = route or model_route(context, session)
    if selection:
        config = resolve_runtime_model(selection, context=context, session=session)
        if not compatible(config):
            raise AppError("MODEL_NOT_AVAILABLE", "当前主智能体模型不可用，请重新选择", 409)
        return "deepseek", config.model, _credential(config), MESSAGES_ROOT, (selection, config.config_version)
    if mode == "fixture":
        return "fixture", "zhangpu-fixture", "local-fixture-only", f"http://127.0.0.1:{PORT}", None
    if mode == "deepseek":
        key = os.environ.get("ZHANGPU_HARNESS_DEEPSEEK_KEY")
        if key:
            return "deepseek", os.environ.get("ZHANGPU_HARNESS_MODEL", DEFAULT_DEEPSEEK), key, MESSAGES_ROOT, None
        raise AppError("MODEL_CREDENTIAL_MISSING", "主智能体的启动配置缺少密钥，请联系管理员", 503)
    if reason == "choose":
        raise AppError("HARNESS_UNAVAILABLE", "有多个可用模型，请先选定主智能体模型", 409)
    if reason == "tools":
        raise AppError("HARNESS_UNAVAILABLE", "现有 DeepSeek 模型未开启工具调用，请先配置主智能体模型", 409)
    raise AppError("HARNESS_UNAVAILABLE", "Yai 主智能体尚未配置模型", 503)


def frame(payload):
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"


def record(context, run_id, action, details):
    with SessionLocal.begin() as session:
        audit(session, context, action, "harness_task", run_id, details)


def review_requested(message):
    return bool(re.search(r"^(?:请|先|你|帮我|现在|让|麻烦|\s)*(?:委派|安排|请|让)(?:一位|一个|独立的?|专门的?|\s)*"
                          r"(?:资料审阅员|子智能体|审阅员)", message)
                and not re.search(r"无需|别委派|不(?:要|用|必|需要)委派|如何|能否|可以吗", message))


def answer_integrity(text, alternate=None):
    """Use an intact copy only if both sides of a single gap match exactly.

    Only a single missing Han character can be recovered from the last
    public assistant event. Never infer numbers, identifiers or amounts.
    If the original text is damaged as well, surface the defect in place.
    """
    if "\ufffd" not in text:
        return text, "ok"
    parts = re.split(r"\ufffd+", text)
    if len(parts) == 2 and isinstance(alternate, str):
        before, after = parts
        if (len(before) >= 3 and len(after) >= 3 and len(alternate) == len(before) + len(after) + 1
                and alternate.startswith(before) and alternate.endswith(after)
                and re.fullmatch(r"[\u3400-\u9fff]", alternate[len(before)])):
            return alternate, "same_turn_copy"
    readable = re.sub(r"\ufffd+", "〔缺字〕", text)
    return "回复中有缺字，已在原处标出，请核对原始资料。\n\n" + readable, "damaged"


def check_claims(answer, runs, projects, children, needs_review):
    """A model's prose is not evidence of having executed a tool."""
    if needs_review and not children:
        return "本次没有收到独立审阅员的完成回执，不能确认已完成委派核对。"
    if not runs and projects.missing_target and not projects.ambiguous:
        return "没有找到指定名称的可用项目，请核对名称和访问权限。本次未提交运行。"
    if not runs and (projects.ambiguous or (projects.requested and not projects.requested.accepts_text)):
        return ("有多个项目符合名称，请指定要运行的项目。" if projects.ambiguous
                else "指定项目已修改或需要额外参数，请在工作室核对。本次未提交运行。")
    if (any(key not in runs for key in re.findall(r"(?<![a-zA-Z0-9_])run_[a-zA-Z0-9_-]+", answer))
            or (not runs and (projects.searched or reuse_requested(projects.message) or reusable_request(projects.message)) and re.search(
                r"已(?:经)?(?:成功)?(?:实际)?(?:发起|运行|提交|执行|试跑|创建|复用|调用)|"
                # Structured tool results can contain a submitted item count.
                # Keep checking status values, prose, and every claimed run ID.
                r'(?:试跑|运行|执行|调用)(?:成功|完成|中)|(?:已建好|已生成草稿)|'
                r'\b(?:submitted(?!"\s*:\s*\d+\s*[,}])|executed|ran successfully)\b',
                answer, re.I))):
        return "本轮没有对应的项目运行回执，无法确认已运行。请查看项目运行记录核实。"
    return answer


async def execute(task, context, model_config, run_id, binding):
    mode, model, key, endpoint, model_pin = model_config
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
        extensions = ExtensionTurn(binding, run_id)
        projects = ProjectTurn(binding, task.message, model_pin=model_pin)
        tables = TableBindings(task.message)
        needs_review = review_requested(task.message)
        tool_requests = []
        denied = []
        failure = {}

        async def verify_evidence(session, caller):
            extensions.verify(session, caller)
            try:
                projects.verify(session, caller)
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
                async with asyncio.timeout(155):
                    packet = json.loads(await asyncio.wait_for(reader.readline(), 3))
                    if not isinstance(packet, dict) or not hmac.compare_digest(str(packet.get("token", "")), capability):
                        return
                    name = packet.get("name")
                    args = packet.get("args")
                    if calls >= MAX_CALLS or not isinstance(name, str) or (name not in ARGUMENTS and name not in EXTENSIONS and name not in PROJECT_TOOLS) or not isinstance(args, dict):
                        writer.write(frame({"error": "工具调用未获授权或次数已达上限"}))
                    else:
                        calls += 1
                        tool_requests.append(name)
                        try:
                            with SessionLocal() as session:
                                caller = binding.resolve(session)
                                args = tables.bind(name, args)
                                if name == "run_agent":
                                    if run_forbidden(task.message):
                                        raise AppError("PROJECT_SCOPE_DENIED", "本轮不执行智能体。", 403)
                                    await verify_evidence(session, caller)
                                    agent_id = args.get("agent_id")
                                    if projects.issued or not isinstance(agent_id, str) or agent_id in agent_calls or len(agent_calls) >= 2:
                                        raise AppError("RUN_LIMIT", "本轮智能体调用已达上限", 429)
                                    agent_calls.add(agent_id)
                                if name in PROJECT_TOOLS:
                                    session.close()
                                    value, refs = await projects.use(name, args, packet.get("role"), verify_evidence, agent_calls)
                                    caller = binding.resolve(session)
                                elif name in EXTENSIONS:
                                    session.close()
                                    value, refs = await extensions.use(name, args, packet.get("role") != "main", verify_evidence)
                                    caller = binding.resolve(session)
                                else:
                                    value, refs = await execute_tool(name, args, caller, session, binding=binding)
                                if len(frame(value)) > 24000:
                                    raise AppError("RESULT_TOO_LARGE", "工具结果过大，请缩小查询范围", 422)
                                audit(session, caller, "harness.tool", "harness_task", run_id, {
                                    "tool": name, "sources": [ref["ref"] for ref in refs],
                                })
                                session.commit()
                            if name in {"run_agent", "run_project", "create_project"}:
                                delegated_runs.add(value["run_id"])
                                if name in PROJECT_TOOLS:
                                    extensions.notifications.put_nowait({"event": "project", "project": dict(projects.receipt)})
                                value = await agent_result(value, binding)
                                if name in PROJECT_TOOLS:
                                    projects.receipt["run_status"] = value["status"]
                                    extensions.notifications.put_nowait({"event": "project", "project": dict(projects.receipt)})
                            with SessionLocal() as session:
                                binding.resolve(session)
                            if name != "run_agent" and name not in EXTENSIONS and name not in PROJECT_TOOLS:
                                tables.observe(name, args, value)
                                evidence.append((name, args, hashlib.sha256(frame(value)).digest()))
                            sources.update((ref["ref"], ref) for ref in refs)
                        except AppError as exc:
                            denied.append((name, exc.code))
                            record(context, run_id, "harness.tool_denied", {"tool": name, "code": exc.code})
                            visible_codes = {"RESULT_TOO_LARGE", "HARNESS_SOURCE_UNGOVERNED", "APPROVAL_DECLINED",
                                             "ALREADY_ISSUED", "EXTENSION_UNAVAILABLE", "TOOL_TIMEOUT", "TOOL_ERROR",
                                             "OUTCOME_UNKNOWN", "PROJECT_PLAN_INVALID", "PROJECT_MODEL_REQUIRED",
                                             "PROJECT_NOT_RUNNABLE", "PROJECT_SEARCH_REQUIRED", "PROJECT_SCOPE_DENIED",
                                             "PROJECT_EXISTS", "RUN_LIMIT", "TABLE_INPUT_INVALID"}
                            message = exc.message if exc.code in visible_codes else "资料未授权、不可用或参数有误"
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

        yield frame({"event": "start", "run_id": run_id, "mode": mode, "model": model})
        next_heartbeat = time.monotonic() + 5
        process = None
        server = None
        # The launcher gives each instance its own TEMP, including isolated test instances.
        with TemporaryDirectory(prefix="yai-turn-") as temporary, ExitStack() as leases:
            try:
                with SessionLocal() as session:
                    caller = binding.resolve(session)
                    native_patches = leases.enter_context(pinned_patches(caller, session))
                    from app.agents.deepseek_tools import CHAT_MODELS, thinking
                    use_thinking = mode == "deepseek" and model in CHAT_MODELS
                    if model_pin:
                        pinned = resolve_runtime_model(model_pin[0], context=caller, session=session,
                                                       expected_version=model_pin[1])
                        if not compatible(pinned):
                            raise AppError("MODEL_NOT_AVAILABLE", "主智能体的工具权限已发生变化，请重新选择。", 409)
                        use_thinking = use_thinking and thinking(pinned)
                server = await asyncio.start_server(use_tool, "127.0.0.1", 0, limit=16384)
                env = {
                    name: os.environ[name] for name in ("SystemRoot", "WINDIR", "PATH", "PATHEXT", "COMSPEC")
                    if name in os.environ
                }
                env.update({
                    "DSH_HOME": temporary, "HOME": temporary, "USERPROFILE": temporary,
                    "TEMP": temporary, "TMP": temporary, "TMPDIR": temporary, "ZHANGPU_MODEL": model,
                    "ZHANGPU_MODEL_KEY": key, "ZHANGPU_MODEL_URL": endpoint,
                    "ZHANGPU_TOOL_THINKING": "enabled" if use_thinking else "disabled",
                    "ZHANGPU_TOOL_PORT": str(server.sockets[0].getsockname()[1]), "ZHANGPU_TOOL_TOKEN": capability,
                    "OTEL_SDK_DISABLED": "true",
                })
                # Cold start, one bounded model turn with tool calls and a possible
                # final receipt wait. Heartbeats keep the original stream open.
                async with asyncio.timeout(1020):
                    process = await asyncio.create_subprocess_exec(
                        node_executable(), str(BRIDGE / "run.mjs"), cwd=temporary, env=env,
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                    )
                    process.stdin.write(frame({
                        "message": task.message, "recent_questions": task.recent_questions,
                        "nativePatches": [str(path) for path in native_patches],
                        "intent": {"review": needs_review, "reusable": reusable_request(task.message),
                                   "reuse": reuse_requested(task.message), "noRun": run_forbidden(task.message)},
                    }))
                    await process.stdin.drain()
                    process.stdin.close()
                    while True:
                        while not extensions.notifications.empty():
                            with SessionLocal() as session:
                                binding.resolve(session)
                            yield frame(extensions.notifications.get_nowait())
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
                            tool = event["tool"]
                            if native_patches and tool not in ARGUMENTS and tool not in EXTENSIONS and tool not in PROJECT_TOOLS and tool != "delegate_review":
                                record(context, run_id, "harness.native_tool_requested", {"tool": tool})
                            yield frame({"event": kind, "tool": tool})
                        elif kind in ("child_start", "child_done"):
                            child = event["child_id"]
                            if kind == "child_done":
                                children_completed.add(child)
                            yield frame({"event": kind, "child_id": child, "role": event["role"]})
                        elif kind == "answer":
                            while not extensions.notifications.empty():
                                yield frame(extensions.notifications.get_nowait())
                            answer = str(event["text"]).strip()
                            metrics = {key: value for key, value in (event.get("metrics") or {}).items()
                                       if key in {"steps", "responses", "retries", "toolErrors", "thinkingResponses", "thinkingToolResponses"}
                                       and isinstance(value, int) and value >= 0}
                            if not answer:
                                raise ValueError("incomplete workflow")
                            # A lookup is not a run. For an explicit, unambiguous
                            # named invocation, finish the requested operation when
                            # the model stopped after discovery. Never replay an
                            # attempted/uncertain action, or revive a denied call.
                            if (projects.requested and projects.requested.accepts_text and not projects.ambiguous
                                    and not projects.attempted and not projects.issued and not denied
                                    and projects.searched and projects.requested.id in projects.seen
                                    and not native_patches and not needs_review and not children_completed
                                    and set(tool_requests) == {"find_projects"} and calls < MAX_CALLS):
                                yield frame({"event": "tool", "tool": "run_project", "origin": "named_request"})
                                value, refs = await projects.use("run_project", {"id": projects.requested.id},
                                                                 "main", verify_evidence, agent_calls)
                                delegated_runs.add(value["run_id"])
                                sources.update((ref["ref"], ref) for ref in refs)
                                record(context, run_id, "harness.tool", {"tool": "run_project",
                                       "origin": "named_request", "sources": [value["run_id"]]})
                                yield frame({"event": "project", "project": dict(projects.receipt)})
                                # Read only this ID while the scheduler completes.
                                waiter = asyncio.create_task(agent_result(value, binding))
                                try:
                                    while not waiter.done():
                                        if not (await asyncio.wait({waiter}, timeout=5))[0]:
                                            yield frame({"event": "heartbeat"})
                                    outcome = waiter.result()
                                finally:
                                    if not waiter.done():
                                        waiter.cancel()
                                        await asyncio.gather(waiter, return_exceptions=True)
                                projects.receipt["run_status"] = outcome["status"]
                                yield frame({"event": "project", "project": dict(projects.receipt)})
                            with SessionLocal.begin() as session:
                                caller = binding.resolve(session)
                                await verify_evidence(session, caller)
                                if projects.receipt:
                                    run = read_agent_run(session, caller, projects.receipt["run_id"])
                                    projects.receipt["run_status"] = run["status"]
                                    answer = project_answer(projects.receipt, run)
                                    if re.search(r"运行(?:编号|号|ID)|run[_ ]?id", task.message, re.I) and run["id"] not in answer:
                                        answer += "\n运行编号 " + run["id"]
                                else:
                                    answer = check_claims(answer, delegated_runs, projects, children_completed, needs_review)
                                # Never replace a verified workflow's output with model prose.
                                alternate = None if projects.receipt else event.get("same_turn_text")
                                answer, integrity = answer_integrity(answer, alternate)
                                notes = comparison_notes(answer)
                                binding.resolve(session)
                                audit(session, caller, "harness.completed", "harness_task", run_id, {
                                    "children": sorted(children_completed), "sources": list(sources), "mode": mode,
                                    "model": model, "denied_count": len(denied), "metrics": metrics,
                                    "response_integrity": integrity, "comparison_warnings": len(notes),
                                })
                            finished = True
                            yield frame({"event": "answer", "text": answer[:12000], "sources": list(sources.values()),
                                         "model": model, "tool_errors": max(len(denied), metrics.get("toolErrors", 0)),
                                         "metrics": metrics, "response_integrity": integrity,
                                         **({"review_notes": notes} if notes else {}),
                                         **({"project": projects.receipt} if projects.receipt else {})})
                        else:
                            if kind == "error" and isinstance(event.get("failure"), dict):
                                info = event["failure"]
                                if re.fullmatch("[A-Z0-9_]{1,60}", str(info.get("code", ""))):
                                    failure["provider_code"] = info["code"]
                                if type(info.get("status")) is int and 400 <= info["status"] <= 599:
                                    failure["upstream_status"] = info["status"]
                                counts = event.get("metrics")
                                if isinstance(counts, dict):
                                    failure["metrics"] = {k: v for k, v in counts.items()
                                                          if k in {"steps", "responses", "retries", "toolErrors", "thinkingResponses", "thinkingToolResponses"}
                                                          and type(v) is int and 0 <= v <= 10000}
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
                        if isinstance(error, TimeoutError):
                            failure.setdefault("provider_code", "TURN_TIMEOUT")
                        record(context, run_id, "harness.failed", {"mode": mode, **failure})
                        if projects.receipt:
                            # A turn may fail after a separately persisted project
                            # run has been issued. Report its ID without replaying it.
                            try:
                                with SessionLocal() as session:
                                    caller = binding.resolve(session)
                                    projects.verify(session, caller)
                                    read_agent_run(session, caller, projects.receipt["run_id"])
                            except AppError:
                                yield frame({"event": "error", "code": "HARNESS_SCOPE_CHANGED",
                                             "message": "访问范围已变化，已停止显示本次结果。"})
                            else:
                                yield frame({"event": "project", "project": projects.receipt})
                                yield frame({"event": "error", "message": "主智能体未能完成汇总。项目已提交，请查看本次运行，避免重复提交。"})
                        else:
                            detail = (f"模型服务返回 HTTP {failure['upstream_status']}。" if "upstream_status" in failure else "")
                            timeout = failure.get("provider_code") in {"TIMEOUT", "TURN_TIMEOUT"}
                            message = ("等待模型回复超时。请核对本次记录，系统没有自动重发。" if timeout else
                                       "主智能体本次未能完成请求。" + detail + "请核对本次记录后再决定是否重试。")
                            yield frame({"event": "error", "message": message, **failure})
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
    context = identity(request)
    binding = TurnBinding.bind(context, session)
    state = {"mode": _default_route([])[0], "scope_epoch": binding.digest}
    if not runtime_ready():
        return {**state, "available": False, "reason": "runtime"}
    try:
        route = model_route(context, session)
        state["mode"], _, reason = route
        if reason:
            return {**state, "available": False, "reason": reason}
        # Check the same local prerequisites as submission. No inference or network probe.
        configuration(context, session, route)
    except AppError as exc:
        if exc.status_code not in {403, 404, 409, 422, 503}:
            raise
        reason = "credential" if exc.code.startswith("MODEL_CREDENTIAL_") else "selection"
        return {**state, "available": False, "reason": reason}
    return {**state, "available": True}


@router.get("/multiagent/agents")
def agents(request: Request, session=Depends(get_session)):
    context = identity(request)
    require_any_permission(context, session, RUN_PERMISSIONS)
    return {"items": authorized_agents(session, context)}


@router.post("/multiagent/tasks")
def start(task: Task, request: Request, session=Depends(get_session)):
    context = identity(request)
    binding = TurnBinding.bind(context, session)
    if not runtime_ready():
        raise AppError("HARNESS_UNAVAILABLE", "DeepSeek Harness 运行时尚未安装", 503)
    config = configuration(context, session)
    run_id = secrets.token_hex(12)
    audit(session, context, "harness.requested", "harness_task", run_id, {
        "mode": config[0],
    })
    return StreamingResponse(execute(task, context, config, run_id, binding),
                             media_type="application/x-ndjson", headers={"X-Accel-Buffering": "no"})

