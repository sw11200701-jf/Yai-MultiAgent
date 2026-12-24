"""Private draft admission and genuine DAG runs against an isolated scripted model."""
from contextlib import ExitStack
import json
from pathlib import Path
import secrets
import sys
from tempfile import TemporaryDirectory

import httpx

from harness_extensions_smoke import (
    Client, HARNESS, NODE, PYTHON, ROOT, await_http, configured_environment,
    free_port, serve_api, service,
)


def connect_model(owner, port):
    provider = owner.call("POST", "/model-providers", 201, json={
        "name": "项目试跑验收", "base_url": f"http://127.0.0.1:{port}/v1",
        "auth_type": "none", "allow_private_network": True, "timeout_seconds": 10,
    }).json()
    return owner.call("POST", f"/model-providers/{provider['id']}/models", 201, json={
        "name": "试跑验收", "model_name": "zhangpu-fixture", "workspace_use": True,
        "context_window": 8192, "max_output_tokens": 2048,
    }).json()


def turn(client, message):
    events = client.run_task({"message": message})
    assert events[-1]["event"] == "answer", events
    print("TURN", [e["tool"] for e in events if e["event"] == "tool"], events[-1]["text"][:170], flush=True)
    return events


def trial(owner, member, task, kind, total, previous=None, published=False):
    events = turn(owner, task)
    tools = [e["tool"] for e in events if e["event"] == "tool"]
    assert tools == ["find_projects", "run_project" if previous else "create_project"], events
    answer = events[-1]
    assert answer.get("project"), events
    project = answer["project"]
    receipts = [e["project"] for e in events if e["event"] == "project"]
    assert receipts[-1] == project and all(p["run_id"] == project["run_id"] for p in receipts)
    assert project["kind"] == kind and project["created"] == (previous is None), project
    assert project["status"] == ("published" if published else "draft"), project
    if previous:
        assert project["id"] == previous["id"] and project["run_id"] != previous["run_id"]
    assert bool(project.get("reuse_reason")) == project["created"]
    key = project["id"]
    path = f"/{kind}s/{key}"
    record = owner.call("GET", "/runs/" + project["run_id"]).json()
    assert record["status"] == project["run_status"] == "succeeded", (project, record.get("error"))
    assert f"{total} 件" in answer["text"] and f"{total} 件" in json.dumps(record["outputs"], ensure_ascii=False)
    assert answer["sources"][0]["ref"] == record["id"]
    listing = owner.call("GET", f"/runs?{kind}_id={key}").json()["items"]
    assert any(row["id"] == record["id"] for row in listing), listing
    current = owner.call("GET", path).json()
    if not published:
        assert current["publication"]["status"] == "draft" and current["publication"]["visibility"] == "private"
        member.call("GET", path, 404)
        member.call("GET", "/runs/" + project["run_id"], 404)
        assert key not in {p["id"] for p in member.call("GET", "/agents/conversations").json()["items"]}
        assert key not in {p["id"] for p in owner.call("GET", "/agents/conversations").json()["items"]}
        assert task not in json.dumps(current, ensure_ascii=False)
        if kind == "agent":
            member.call("GET", "/workflows/" + current["main_workflow_id"], 404)
            assert not owner.call("GET", path + "/versions").json()["items"]
    return project


def check_draft_history(owner, member, password, project):
    # Importing an unrelated policy changes the global policy counter.
    # Completed, input-only trials remain readable in the initiating session.
    kb = owner.call("POST", "/knowledge-bases", 201, json={"name": "独立差旅制度"}).json()["id"]
    doc = owner.call("POST", f"/knowledge-bases/{kb}/documents", 201,
                     files={"file": ("policy.txt", "本次无关的制度修订".encode(), "text/plain")}).json()
    path = "/knowledge/documents/" + doc["id"]
    ver = owner.call("POST", path + "/parse", json={}).json()
    owner.call("POST", path + "/publish", json={"version_id": ver["id"]})
    rid = project["run_id"]
    with Client(str(owner.base_url).rstrip("/")) as other:
        other.sign_in("login", "project_owner", password)
        for suffix in ("", "/events", "/trace"):
            url = "/runs/" + rid + suffix
            for denied in (member, other):
                denied.call("GET", url, 404)
            data = owner.call("GET", url).json()
            if not suffix:
                assert data["id"] == rid and data["status"] == "succeeded"
            else:
                assert data
    print("COMPLETED_DRAFT_SESSION_AND_HISTORY_OK", flush=True)


def exercise(owner, member, port, password):
    assert not owner.call("GET", "/workflows").json()["items"]
    assert not owner.call("GET", "/agents").json()["items"]
    task = "每周都要汇总工单周报，完成12件，待处理8件"
    damaged = turn(owner, "FIXTURE_DAMAGED_TEXT")[-1]
    assert damaged["response_integrity"] == "damaged" and "\ufffd" not in damaged["text"]
    assert "〔缺字〕" in damaged["text"] and "325.35" in damaged["text"]
    assert damaged["metrics"]["responses"] == 1 and damaged["metrics"]["retries"] == 0
    print("DAMAGED_PUBLIC_RESPONSE_NO_RETRY_OK", flush=True)
    one_off = turn(owner, "只分析这次工单周报，完成12件，待处理8件")[-1]
    assert "20 件" in one_off["text"] and "project" not in one_off
    missing = turn(owner, task)[-1]
    assert "20 件" in missing["text"] and "可试跑" in missing["text"] and "project" not in missing
    assert not owner.call("GET", "/workflows").json()["items"]
    connect_model(owner, port)
    flow = trial(owner, member, task, "workflow", 20)
    trial(owner, member, "新的工单周报，完成4件，待处理5件", "workflow", 9, flow)
    agent = trial(owner, member, "帮我创建工单核算助手，完成17件，待处理6件", "agent", 23)
    trial(owner, member, "使用工单核算助手，完成14件，待处理8件", "agent", 22, agent)
    check_draft_history(owner, member, password, agent)
    count_before = len(owner.call("GET", "/runs").json()["items"])
    for request in ("只查看工单核算助手，不要运行", "如何调用工单核算助手？", "请调用「另一位工单核算助手」"):
        event = turn(owner, request + "，模拟检索停步，完成1件，待处理2件")[-1]
        assert not event.get("sources")
        assert "run_invented" not in event["text"] and not event.get("project")
    assert len(owner.call("GET", "/runs").json()["items"]) == count_before
    mistaken = turn(owner, "请调用「另一位工单核算助手」，完成1件，待处理2件。")[-1]
    assert "未提交运行" in mistaken["text"] and not mistaken.get("project")
    assert len(owner.call("GET", "/runs").json()["items"]) == count_before
    print("NAMED_MISSING_NO_SUBSTITUTION_OK", flush=True)
    direct = turn(owner, "请调用已有的智能体「工单核算助手」，模拟检索停步，完成3件，待处理5件。返回运行编号。")
    assert [e.get("tool") for e in direct if e["event"] == "tool"] == ["find_projects", "run_project"]
    assert any(e.get("origin") == "named_request" for e in direct)
    item = direct[-1]["project"]
    assert item["id"] == agent["id"] and not item["created"] and item["run_status"] == "succeeded"
    assert "8 件" in direct[-1]["text"] and item["run_id"] in direct[-1]["text"] and "run_invented" not in direct[-1]["text"]
    assert len(owner.call("GET", "/runs").json()["items"]) == count_before + 1
    print("LOOKUP_ONLY_NAMED_REQUEST_ONCE_REAL_RECEIPT_OK", flush=True)
    assert len(owner.call("GET", "/agents").json()["items"]) == 1
    assert len(owner.call("GET", "/workflows").json()["items"]) == 2
    print("PROJECTS_CREATE_REUSE_PRIVATE_OK", flush=True)
    # A human editing the workflow invalidates automatic draft reuse.
    path = "/workflows/" + flow["id"]
    changed = owner.call("GET", path).json()
    assert [n["ui"]["label"] for n in changed["nodes"] if n["type"] == "llm"] == ["汇总工单", "生成周报"]
    changed["nodes"][1]["ui"]["label"] = "人工修订"
    edited = owner.call("PUT", path, json=changed).json()
    probe = turn(owner, "工单周报，完成14件，待处理3件")
    assert not any(e["event"] == "project" for e in probe), probe
    assert len(owner.call("GET", "/runs?workflow_id=" + flow["id"]).json()["items"]) == 2
    # The owner explicitly publishes in this disposable space. Check that
    # both release paths switch to the pinned version, never another draft.
    published = owner.call("POST", path + "/publish", 201, json={
        "expected_revision": 0, "visibility": "private", "expected_graph_sha256": edited["graph_sha256"],
    }).json()
    assert published["version"] == 1, published
    trial(owner, member, "分析工单周报，完成19件，待处理7件", "workflow", 26, flow, published=True)
    version = owner.call("POST", "/agents/" + agent["id"] + "/publish", 201, json={}).json()
    assert version["version"] == 1 and version["publication"]["visibility"] == "private"
    trial(owner, member, "使用工单核算助手，完成24件，待处理7件", "agent", 31, agent, published=True)
    member.call("GET", path, 404)
    member.call("GET", "/agents/" + agent["id"], 404)
    print("PROJECTS_EDIT_HUMAN_RELEASE_REUSE_OK", flush=True)
    # The admission receipt must survive a model error. Never invent a success,
    # issue a second run, publish, or expose the failed draft to another user.
    for scenario, expected in (("异常", "outcome_unknown"), ("格式", "failed")):
        failed = turn(owner, f"每周验证{scenario}工单周报，完成10件，待处理5件")[-1]
        item = failed["project"]
        assert item["created"] and item["run_status"] == expected and "未完成" in failed["text"], failed
        route = "/workflows/" + item["id"]
        assert owner.call("GET", route).json()["publication"]["status"] == "draft"
        items = owner.call("GET", "/runs?workflow_id=" + item["id"]).json()["items"]
        assert len(items) == 1 and items[0]["status"] == expected and items[0]["id"] == item["run_id"]
        member.call("GET", route, 404)
        member.call("GET", "/runs/" + item["run_id"], 404)
        print("RECEIPT_NO_REPLAY", expected, item["run_id"], flush=True)
    print("PROJECT_TRIAL_FAILURE_PRIVATE_NO_REPLAY_OK", flush=True)
    interrupted = owner.run_task({"message": "模拟汇总中断，工单周报，完成14件，待处理2件"})
    assert interrupted[-1]["event"] == "error" and "避免重复提交" in interrupted[-1]["message"], interrupted
    ids = {e["project"]["run_id"] for e in interrupted if e["event"] == "project"}
    assert len(ids) == 1
    run = owner.call("GET", "/runs/" + ids.pop()).json()
    assert run["status"] == "succeeded" and "16 件" in json.dumps(run["outputs"], ensure_ascii=False)
    print("PROJECT_SUMMARY_INTERRUPTED_ORIGINAL_RECEIPT_OK", flush=True)


def main():
    with ExitStack() as stack:
        temp = Path(stack.enter_context(TemporaryDirectory(prefix="yai-projects-")))
        env = configured_environment("fixture", temp / "data", temp)
        model_port = free_port()
        env.update(ZHANGPU_VERIFY_FIXTURE="1", ZHANGPU_HARNESS_DEBUG="1", ZHANGPU_FIXTURE_PORT=str(model_port))
        model = stack.enter_context(service([NODE, HARNESS / "fixture-model.mjs"], env, HARNESS, temp / "model.log"))
        http = stack.enter_context(httpx.Client(trust_env=False))
        await_http(http, f"http://127.0.0.1:{model_port}/", model, 404)
        port = free_port()
        base = f"http://127.0.0.1:{port}"
        api = stack.enter_context(service([PYTHON, "-B", __file__, "--serve-api", str(port), str(model_port)],
                                          env, ROOT, temp / "api.log"))
        await_http(http, base + "/healthz", api, 200)
        owner = stack.enter_context(Client(base))
        member = stack.enter_context(Client(base))
        password = secrets.token_urlsafe(24) + "@X1"
        owner.sign_in("setup", "project_owner", password)
        user = owner.call("POST", "/users", 201, json={"username": "project_member", "role_id": "member"}).json()
        member.sign_in("login", "project_member", user["initial_password"])
        member.call("POST", "/auth/password", json={"current_password": user["initial_password"],
                                                     "new_password": secrets.token_urlsafe(24)})
        member.token = member.call("GET", "/auth/csrf").json()["csrf_token"]
        exercise(owner, member, model_port, password)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--serve-api"]:
        serve_api(*map(int, sys.argv[2:]))
    else:
        main()
