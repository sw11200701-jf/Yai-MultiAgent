"""Run-only acceptance in a fresh store. --live makes metered DeepSeek calls.

By default exercise the test gateway only. Never upload files, use a customer
database, pass a credential in argv, or publish a project in either mode.
"""
import argparse
from contextlib import ExitStack, contextmanager
from getpass import getpass
import json
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile
import time

import httpx

from harness_projects_smoke import (
    Client, HARNESS, NODE, PYTHON, ROOT, await_http, configured_environment,
    connect_model, free_port,
)


class CheckFailed(Exception):
    pass


def check(ok, message):
    if not ok:
        raise CheckFailed(message)


@contextmanager
def isolated_process(command, cwd, env):
    # Deliberately do not persist API or provider logs.
    process = subprocess.Popen([str(s) for s in command], cwd=cwd, env=env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        yield process
    finally:
        if process.poll() is None:
            process.terminate()
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=10)


def catalog(client, name, key):
    # This single-owner temporary catalog has no members or shared data.
    provider = client.call("POST", "/model-providers", 201, json={
        "name": "临时隔离验收", "base_url": "https://api.deepseek.com/v1", "auth_type": "api_key",
        "api_key": key, "timeout_seconds": 60, "allow_private_network": False,
    }).json()
    model = client.call("POST", "/model-providers/" + provider["id"] + "/models", 201, json={
        "name": "验收用主智能体", "model_name": name,
        "context_window": 32768, "max_output_tokens": 4096, "workspace_use": True,
        "capabilities": {"tools": True},
    }).json()
    options = client.call("GET", "/multiagent/model").json()["options"]
    check(model["id"] in [entry["id"] for entry in options], "临时模型无法用于主智能体")
    client.call("PUT", "/multiagent/model", json={"model_id": model["id"]})
    status = client.call("GET", "/multiagent/status").json()
    check(status["available"] and status["mode"] == "catalog", "未成功绑定主模型")
    return model["id"]


def task(client, prompt, count, kind=None, previous=None):
    label = ("复用" if previous else "新建") + ("工作流" if kind == "workflow" else "智能体") if kind else "单次分析"
    print("START", label, flush=True)
    events = client.run_task({"message": prompt})
    end = events[-1]
    refs = {event["project"]["run_id"] for event in events if event["event"] == "project"}
    if refs:
        print("RECEIPTS", *sorted(refs), flush=True)
    check(end["event"] == "answer", label + "未完成，禁止自动重提")
    receipt = end.get("project")
    total = re.compile(r"(?<![0-9])" + str(count) + r"(?![0-9])")
    if not kind:
        check(not receipt and not refs and total.search(end["text"]), "一次性分析出错或擅自创建了项目")
        check(not any(client.call("GET", "/" + resource).json()["items"]
                      for resource in ("workflows", "agents", "runs")), "一次性任务留下项目或运行")
        print("ONCE_OK", count, flush=True)
        return
    check(receipt and receipt["kind"] == kind, label + "未按预期选择项目类型")
    check(receipt["created"] == (previous is None) and receipt["status"] == "draft", "未维持私有草稿")
    check(refs == {receipt["run_id"]}, "试跑记录缺失或重复")
    tools = [e.get("tool") for e in events if e["event"] == "tool"]
    expected = "run_project" if previous else "create_project"
    check("find_projects" in tools and expected in tools and tools.index("find_projects") < tools.index(expected),
          "没有先查找可复用的项目")
    if previous:
        check(receipt["id"] == previous["id"] and receipt["run_id"] != previous["run_id"], "没有复用原项目或本次未独立运行")
    path = "/" + kind + "s/" + receipt["id"]
    project = client.call("GET", path).json()
    policy = project["publication"]
    check(policy["visibility"] == "private" and policy["status"] == "draft", "私有草稿状态异常")
    check(prompt not in json.dumps(project, ensure_ascii=False), "项目保留了完整的当次问题")
    check(not client.call("GET", "/agents/conversations").json()["items"], "发现未经确认的发布")
    if kind == "agent":
        check(not client.call("GET", path + "/versions").json()["items"], "智能体已被发布")
    run_path = "/runs/" + receipt["run_id"]
    deadline = time.monotonic() + 150
    while True:
        record = client.call("GET", run_path).json()
        if record["status"] not in ("queued", "running", "resuming") or time.monotonic() >= deadline:
            break
        time.sleep(2)
    check(record["status"] == "succeeded", label + "试跑状态为 " + record["status"])
    check(total.search(json.dumps(record["outputs"], ensure_ascii=False)), label + "数值不符合预期")
    if receipt["run_status"] == "succeeded":
        check(total.search(end["text"]), "主智能体汇总遗漏结果")
    rows = client.call("GET", "/runs?" + kind + "_id=" + receipt["id"]).json()["items"]
    check(len(rows) == (2 if previous else 1)
          and all(x["source_asset"]["name"] == receipt["name"] and x["source_asset"]["kind"] == kind for x in rows),
          "项目历史数量或来源名称异常")
    print("TRIAL_OK", kind, "created" if not previous else "reused", "private", count, flush=True)
    return receipt


def exercise(client):
    task(client, "只分析这次工单周报，完成11件，待处理6件。用阿拉伯数字回答总件数。", 17)
    # Deliberately omit all creation verbs and the project type. The main
    # agent must infer the value of a repeatable two-step process on its own.
    flow = task(client, "每周都要做工单周报，以后每期沿用同一口径，第一步分别统计，第二步复核总数并形成周报。此次"
                "完成12件，待处理8件。请先用这期数据跑一遍，用阿拉伯数字保留合计。", 20, "workflow")
    task(client, "用现有的工单周报工作流处理本期，完成4件，待处理5件，按原口径复核并写出总数。", 9, "workflow", flow)
    agent = task(client, "另建一位只回答总件数的专用智能体，取名工单核算助手。以后会反复核数，无需出周报。"
                 "本次完成17件，待处理6件，请用这些数据试跑，用阿拉伯数字回答合计，先不发布。", 23, "agent")
    task(client, "请用工单核算助手复核，完成14件，待处理8件。用阿拉伯数字回答合计。", 22, "agent", agent)
    check(len(client.call("GET", "/agents").json()["items"]) == 1 and
          len(client.call("GET", "/workflows").json()["items"]) == 2 and
          len(client.call("GET", "/runs").json()["items"]) == 4, "数量不符，可能创建了重复项目或运行")


def run(args):
    if args.live:
        if not sys.stdin.isatty():
            raise CheckFailed("请在本机交互终端运行，密钥不能通过管道传入")
        print("将向 DeepSeek 发送五个合成任务和对应试跑，可能产生模型费用。不会使用已有项目或自动发布。")
        key = getpass("临时验收用 DeepSeek API 密钥（输入隐藏，直接回车取消） ").strip()
        check(key, "已取消，没有提交任务")
    with tempfile.TemporaryDirectory(prefix="yai-private-qa-") as folder, ExitStack() as stack:
        root = Path(folder).resolve()
        env = configured_environment("unconfigured" if args.live else "fixture", root / "data", root)
        port = free_port()
        model_port = free_port()
        while port == model_port:
            model_port = free_port()
        http = stack.enter_context(httpx.Client(trust_env=False))
        if not args.live:
            env.update(ZHANGPU_VERIFY_FIXTURE="1", ZHANGPU_FIXTURE_PORT=str(model_port))
            fixture = stack.enter_context(isolated_process([NODE, HARNESS / "fixture-model.mjs"], HARNESS, env))
            await_http(http, f"http://127.0.0.1:{model_port}/", fixture, 404)
        base = f"http://127.0.0.1:{port}"
        api = stack.enter_context(isolated_process(
            [PYTHON, "-B", ROOT / "tests/harness_projects_smoke.py", "--serve-api", port, model_port], ROOT, env))
        await_http(http, base + "/healthz", api, 200)
        owner = stack.enter_context(Client(base))
        owner.timeout = httpx.Timeout(180)
        owner.sign_in("setup", "isolated_review", secrets.token_urlsafe(28))
        if args.live:
            catalog(owner, args.model, key)
            del key
        else:
            # Validate the same catalog and selection path with a dummy value.
            # Switch it off before any model request. No network requests to a
            # provider are made when configuring these records.
            catalog(owner, args.model, "synthetic-not-a-credential")
            owner.call("PUT", "/multiagent/model", json={"model_id": None})
            connect_model(owner, model_port)
            check(owner.call("GET", "/multiagent/status").json()["mode"] == "fixture", "非本地验收模式")
        exercise(owner)
    print("DEEPSEEK_LIVE_PROJECTS_VERIFIED" if args.live else "ISOLATED_FIXTURE_PROJECTS_VERIFIED")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="通过正式模型接口试跑，会使用模型额度")
    parser.add_argument("--model", default="deepseek-flash", help="支持工具调用的 DeepSeek 模型标识")
    options = parser.parse_args()
    try:
        run(options)
    except CheckFailed as exc:
        print("CHECK_FAILED", str(exc))
        raise SystemExit(1) from None
    except Exception as exc:
        if not options.live:
            raise
        # Never print a provider response, secret, or full request.
        print("CHECK_FAILED", type(exc).__name__, "未完成全部检查，未自动重试。")
        raise SystemExit(1) from None
