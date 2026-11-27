"""End-to-end native plugin acceptance in a temporary Yai instance, using the real Harness."""
from contextlib import ExitStack
import json
from pathlib import Path
import secrets
import sys
from tempfile import TemporaryDirectory

import httpx
from harness_extensions_smoke import (
    Client, HARNESS, NODE, PYTHON, ROOT, await_http, configured_environment, free_port, serve_api, service,
)


MANAGER = "/multiagent/extensions"
SAMPLE = {"name": "yai-dsh-sample-count", "version": "1.0.0"}
NAME = {"name": SAMPLE["name"]}


def unavailable(client, task):
    events = client.run_task(task)
    assert all(event["event"] != "tool" for event in events), events
    assert events[-1].get("text") == "本次对话中没有该原生工具。", events


def member_account(stack, base, owner, username):
    member = stack.enter_context(Client(base))
    user = owner.call("POST", "/users", 201, json={"username": username, "role_id": "member"}).json()
    member.sign_in("login", username, user["initial_password"])
    member.call("POST", "/auth/password", json={"current_password": user["initial_password"],
                                                 "new_password": secrets.token_urlsafe(24)})
    member.token = member.call("GET", "/auth/csrf").json()["csrf_token"]
    return member


def counted(client, task, code):
    events = client.run_task(task)
    assert events[0]["event"] == "start" and events[0]["run_id"], events
    assert [e["tool"] for e in events if e["event"] == "tool"] == ["yai_sample_count"], events
    assert events[-1]["event"] == "answer", events
    answer = json.loads(events[-1]["text"])
    assert answer == {"submitted": 3, "unique": 2, "repeated": [code]}, answer
    print(f"PASS native request {events[0]['run_id']}: tool=yai_sample_count, output={json.dumps(answer)}", flush=True)


def set_access(owner, *, roles=(), members=()):
    response = owner.call("PUT", MANAGER + "/native-access", json={
        **NAME, "role_ids": list(roles), "member_ids": list(members),
    }).json()
    assert set(response["member_ids"]) == set(members) and set(response["role_ids"]) == set(roles), response


def published_market_plugin(owner):
    package = {"name": "dsh-pace-calc", "version": "0.1.1"}
    name = {"name": package["name"]}
    owner.call("POST", MANAGER + "/native-install", json=package)
    owner.call("PUT", MANAGER + "/native-enabled", json=dict(name, enabled=True))
    request = {"message": '调用原生插件 pace_calc\n{"dist":8,"min":36,"sec":0}'}
    events = owner.run_task(request)
    assert [event["tool"] for event in events if event["event"] == "tool"] == ["pace_calc"], events
    assert events[-1]["event"] == "answer", events
    result = json.loads(events[-1]["text"])
    assert result["distanceKm"] == 8 and result["pace"] == "4′30″/km" and result["speedKmh"] == 13.3, result
    owner.call("POST", MANAGER + "/native-uninstall", json=name)
    print(f"PASS marketplace {package['name']}@{package['version']}, run {events[0]['run_id']}: "
          f"pace {result['pace']}, speed {result['speedKmh']} km/h", flush=True)


def main(marketplace=False):
    with ExitStack() as stack:
        root = Path(stack.enter_context(TemporaryDirectory(prefix="yai-native-runtime-")))
        env = configured_environment("fixture", root / "data", root)
        model_port = free_port()
        env.update(ZHANGPU_VERIFY_FIXTURE="1", ZHANGPU_FIXTURE_PORT=str(model_port))
        model = stack.enter_context(service([NODE, HARNESS / "fixture-model.mjs"], env, HARNESS, root / "model.log"))
        http = stack.enter_context(httpx.Client(trust_env=False))
        await_http(http, f"http://127.0.0.1:{model_port}/", model, 404)
        api_port = free_port()
        base = f"http://127.0.0.1:{api_port}"
        api = stack.enter_context(service([PYTHON, "-B", __file__, "--serve-api", str(api_port), str(model_port)],
                                          env, ROOT, root / "api.log"))
        await_http(http, base + "/healthz", api, 200)
        owner = stack.enter_context(Client(base))
        owner.sign_in("setup", "native_owner", secrets.token_urlsafe(24))
        member = member_account(stack, base, owner, "native_member")
        peer = member_account(stack, base, owner, "native_peer")
        items = owner.call("GET", MANAGER + "/native-market", params={"query": SAMPLE["name"]}).json()["items"]
        assert any(item["name"] == SAMPLE["name"] and SAMPLE["version"] in item["installable_versions"]
                   for item in items), items
        owner.call("POST", "/multiagent/tasks", 422, json={"message": "test", "nativePatches": ["anything"]})
        member.call("POST", MANAGER + "/native-install", 403, json=SAMPLE)
        listing = owner.call("POST", MANAGER + "/native-install", json=SAMPLE).json()
        installed, = listing["items"]
        assert all(installed[k] == v for k, v in dict(SAMPLE, enabled=False).items()), listing
        code = secrets.token_hex(6)
        task = {"message": "调用原生插件 yai_sample_count\n" + json.dumps({"samples": f"{code},B02，{code}"}, ensure_ascii=False)}
        unavailable(owner, task)
        member.call("PUT", MANAGER + "/native-enabled", 403, json=dict(NAME, enabled=True))
        owner.call("PUT", MANAGER + "/native-enabled", json=dict(NAME, enabled=True))
        counted(owner, task, code)
        unavailable(member, task)
        access = owner.call("GET", MANAGER + "/native-access", params=NAME).json()
        assert access["role_ids"] == [] and access["member_ids"] == [], access
        member_role, = [option["value"] for option in access["roles"] if option["label"] == "普通用户"]
        assert {member.user_id, peer.user_id} <= {option["value"] for option in access["members"]}, access
        set_access(owner, members=[member.user_id])
        counted(member, task, code)
        unavailable(peer, task)
        member.call("GET", MANAGER + "/native-access", 403, params=NAME)
        member.call("PUT", MANAGER + "/native-access", 403, json={**NAME, "role_ids": [member_role], "member_ids": []})
        member.call("POST", MANAGER + "/native-install", 403, json=SAMPLE)
        member.call("PUT", MANAGER + "/native-enabled", 403, json=dict(NAME, enabled=False))
        member.call("POST", MANAGER + "/native-uninstall", 403, json=NAME)
        set_access(owner)
        unavailable(member, task)
        set_access(owner, roles=[member_role])
        counted(member, task, code)
        counted(peer, task, code)
        owner.call("PUT", MANAGER + "/native-enabled", json=dict(NAME, enabled=False))
        unavailable(owner, task)
        unavailable(peer, task)
        listing = owner.call("POST", MANAGER + "/native-uninstall", json=NAME).json()
        assert listing["items"] == [] and owner.call("GET", MANAGER + "/native-installed").json()["items"] == []
        assert not list((root / "data/native-plugins").glob("*/p-*"))
        owner.call("POST", MANAGER + "/native-install", json=SAMPLE)
        access = owner.call("GET", MANAGER + "/native-access", params=NAME).json()
        assert access["role_ids"] == [] and access["member_ids"] == [], access
        owner.call("PUT", MANAGER + "/native-enabled", json=dict(NAME, enabled=True))
        unavailable(peer, task)
        owner.call("POST", MANAGER + "/native-uninstall", json=NAME)
        if marketplace:
            published_market_plugin(owner)
    print("PASS catalog, member and role calls, management denial, revocation, disable, removal and fresh reinstall")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--serve-api"]:
        serve_api(*map(int, sys.argv[2:]))
    else:
        main(marketplace="--marketplace" in sys.argv[1:])
