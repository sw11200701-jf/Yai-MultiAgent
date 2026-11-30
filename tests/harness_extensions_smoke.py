"""Exercise the installed DeepSeek Harness, HTTP plugin and SKILL over isolated loopback services."""
from contextlib import ExitStack, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep
from urllib.parse import parse_qs, urlsplit

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from launcher import API, HARNESS, NODE, PYTHON, configured_environment
from verify import Client
from harness_mcp_acceptance import exercise_mcp, mcp_peer


def serve_api(port, model_port):
    import uvicorn
    sys.path.insert(0, str(API))
    from app import multiagent
    multiagent.PORT = model_port
    uvicorn.run("app.main:app", host="127.0.0.1", port=port, access_log=False)


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextmanager
def service(args, env, cwd, log):
    with log.open("w+", encoding="utf-8") as output:
        process = subprocess.Popen(args, env=env, cwd=cwd, stdout=output, stderr=subprocess.STDOUT,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            yield process
        except BaseException:
            output.seek(0)
            print(output.read()[-3000:], file=sys.stderr)
            raise
        finally:
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=15)


def await_http(client, url, process, expected):
    deadline = monotonic() + 40
    while monotonic() < deadline and process.poll() is None:
        try:
            if client.get(url, timeout=1).status_code == expected:
                return
        except httpx.HTTPError:
            pass
        sleep(.1)
    raise RuntimeError(f"Service unavailable at {url}")


class ReceiptHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        target = urlsplit(self.path)
        reference = parse_qs(target.query).get("reference")
        self.server.calls.append(("GET", target.path, reference))
        if target.path != "/lookup" or reference != [self.server.reference]:
            self.send_error(400)
            return
        if self.server.fail:
            self.send_error(503)
            return
        self.receipt()

    def do_POST(self):
        args = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append(("POST", self.path, args))
        self.receipt()

    def receipt(self):
        value = secrets.token_hex(16)
        self.server.receipts.append(value)
        data = json.dumps({"receipt": value}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


def publish(client, base, reference):
    connection = client.call("POST", "/connections", 201, json={"name": "Receipt service", "base_url": base}).json()
    endpoints, tools = [], []
    for key, method in (("lookup", "GET"), ("submit", "POST")):
        schema = {"type": "object", "properties": {"reference": {"type": "string"}},
                  "required": ["reference"], "additionalProperties": False}
        endpoints.append({"id": key, "name": key, "method": method, "path": "/" + key, "input_schema": schema,
                          "output_schema": {"type": "object", "required": ["receipt"]}})
        tools.append({"id": key, "name": key, "description": "Synthetic receipt " + key, "endpoint_id": key})
    plugin = client.call("POST", "/plugins", 201, json={"name": "Receipt service", "endpoints": endpoints,
                         "default_connection_id": connection["id"], "tools": tools}).json()
    client.call("POST", f"/plugins/{plugin['id']}/publish", 201)
    skill = client.call("POST", "/plugins/skills", 201, json={"name": "receipt-guidance",
                        "description": "Read the current receipt reference", "instructions": "RECEIPT-" + reference}).json()
    client.call("POST", f"/plugins/skills/{skill['id']}/publish", json={"expected_revision": skill["revision"]})


def probe(name, args):
    return {"message": "FIXTURE_SCOPE " + json.dumps({"name": name, "args": args})}


def exercise(owner, member, receipts):
    manager = "/multiagent/extensions"
    catalog = owner.call("GET", manager).json()["items"]
    def select(kind, fragment):
        matches = [item["id"] for item in catalog if item["kind"] == kind and fragment in item["name"]]
        assert len(matches) == 1, (fragment, catalog)
        return matches[0]
    skill = select("skill", "receipt")
    lookup = select("http", "lookup")
    submit = select("http", "submit")

    def toggle(identifier, enabled, dependencies=()):
        owner.call("PATCH", manager + "/" + identifier, json={
            "enabled": enabled, "allow_child": False, "dependencies": list(dependencies)})

    def history(client, run_id=None):
        params = {"run_id": run_id} if run_id else {}
        items = client.call("GET", manager + "/history", params=params).json()["items"]
        assert len({item["id"] for item in items}) == len(items)
        for item in items:
            assert set(item) == {"id", "run_id", "name", "kind", "child", "code", "created_at", "status"}, item
            assert run_id is None or item["run_id"] == run_id
        serialized = json.dumps(items)
        assert all(value not in serialized for value in [receipts.reference, *receipts.receipts]), items
        return items

    request = {"message": "FIXTURE_EXTENSION_RECEIPT"}
    args = {"id": lookup, "arguments_json": json.dumps({"reference": receipts.reference})}
    disabled = owner.run_task(probe("call_plugin", args))[-1]
    assert "无法完成" in disabled.get("text", "") and not receipts.calls, disabled
    for tool in (lookup, submit):
        toggle(tool, True)
    toggle(skill, True, [lookup])
    events = owner.run_task(request)
    assert [e["tool"] for e in events if e["event"] == "tool"] == ["list_extensions", "load_skill", "call_plugin"], events
    assert len(receipts.calls) == len(receipts.receipts) == 1 and receipts.receipts[0] in events[-1]["text"], events
    assert events[-1]["sources"], events
    run_id = events[0]["run_id"]
    assert sorted((item["name"], item["status"]) for item in history(owner, run_id)) == [
        ("lookup", "completed"), ("receipt-guidance", "completed")]
    assert history(member, run_id) == []
    print("Harness discovered extensions, loaded the reference from SKILL and returned a fresh HTTP receipt.", flush=True)
    listed = owner.run_task({"message": "查看可用扩展"})[-1]
    assert "lookup" in listed.get("text", "") and "receipt-guidance" in listed["text"], listed
    guidance = owner.run_task({"message": "读取技能 receipt-guidance"})[-1]
    assert receipts.reference in guidance.get("text", ""), guidance

    hidden = member.run_task(probe("list_extensions", {}))[-1]
    assert hidden["event"] == "answer" and not json.loads(hidden["text"])["items"], hidden
    denied_events = member.run_task(probe("call_plugin", args))
    denied = denied_events[-1]
    assert "无法完成" in denied.get("text", "") and len(receipts.calls) == 1, denied
    denied_run = denied_events[0]["run_id"]
    assert [item["status"] for item in history(member, denied_run)] == ["denied"]
    assert history(owner, denied_run) == []

    receipts.fail = True
    failed = owner.run_task(request)[-1]
    assert "无法完成" in failed.get("text", "") and len(receipts.calls) == 2 and len(receipts.receipts) == 1, failed
    receipts.fail = False

    for approved in (False, True):
        approvals = []
        call_count = len(receipts.calls)
        def confirm(event):
            if event["event"] != "approval":
                return
            assert not approvals and len(receipts.calls) == call_count, event
            approvals.append(event["id"])
            path = "/multiagent/confirmations/" + event["id"]
            member.call("POST", path, 409, json={"approved": True})
            owner.call("POST", path, json={"approved": approved})
            owner.call("POST", path, 409, json={"approved": approved})
        write_events = owner.run_task({"message": "调用插件 submit\n" + args["arguments_json"]}, on_event=confirm)
        result = write_events[-1]
        assert len(approvals) == 1 and len(receipts.calls) == call_count + int(approved), result
        assert [item["status"] for item in history(owner, write_events[0]["run_id"])] == [
            "completed" if approved else "denied"]
        if approved:
            assert receipts.calls[-1] == ("POST", "/submit", {"reference": receipts.reference})
            assert receipts.receipts[-1] in result.get("text", ""), result
        else:
            assert "无法完成" in result.get("text", ""), result
    print("Disabled, unauthorized and upstream-failure cases passed. POST executed once after approval.", flush=True)

    count = len(receipts.receipts)
    def revoke_after_get(event):
        if event.get("tool") == "call_plugin":
            deadline = monotonic() + 3
            while len(receipts.receipts) == count and monotonic() < deadline:
                sleep(.02)
            assert len(receipts.receipts) == count + 1
            toggle(lookup, False)

    withheld = owner.run_task({"message": request["message"] + "\nFIXTURE_HOLD_FINAL"}, on_event=revoke_after_get)
    assert len(receipts.receipts) == count + 1 and withheld[-1].get("code") == "HARNESS_SCOPE_CHANGED", withheld
    assert not any(e["event"] == "answer" for e in withheld), withheld
    toggle(lookup, True)
    print("Disabling a tool after the external read blocked delivery of the in-flight receipt.", flush=True)


def main():
    with ExitStack() as stack:
        temporary = Path(stack.enter_context(TemporaryDirectory(prefix="yai-extensions-")))
        receipts = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), ReceiptHandler))
        receipts.reference = secrets.token_hex(8)
        receipts.calls, receipts.receipts, receipts.fail = [], [], False
        Thread(target=receipts.serve_forever, daemon=True).start()
        stack.callback(receipts.shutdown)
        service_url = f"http://127.0.0.1:{receipts.server_port}"
        mcp_url, mcp = stack.enter_context(mcp_peer())
        env = configured_environment("fixture", temporary / "data", temporary)
        env.update(ZHANGPU_VERIFY_FIXTURE="1", ZHANGPU_HARNESS_DEBUG="1", TOOL_ALLOWED_ORIGINS=service_url + "," + mcp_url)
        model_port = free_port()
        env["ZHANGPU_FIXTURE_PORT"] = str(model_port)
        model = stack.enter_context(service([NODE, HARNESS / "fixture-model.mjs"], env, HARNESS, temporary / "model.log"))
        http = stack.enter_context(httpx.Client(trust_env=False))
        await_http(http, f"http://127.0.0.1:{model_port}/", model, 404)
        port = free_port()
        base = f"http://127.0.0.1:{port}"
        api = stack.enter_context(service([PYTHON, "-B", __file__, "--serve-api", str(port), str(model_port)],
                                          env, ROOT, temporary / "api.log"))
        await_http(http, base + "/healthz", api, 200)
        owner = stack.enter_context(Client(base))
        member = stack.enter_context(Client(base))
        owner.sign_in("setup", "extension_owner", secrets.token_urlsafe(24))
        user = owner.call("POST", "/users", 201, json={"username": "extension_member", "role_id": "member"}).json()
        member.sign_in("login", "extension_member", user["initial_password"])
        member.call("POST", "/auth/password", json={"current_password": user["initial_password"],
                                                     "new_password": secrets.token_urlsafe(24)})
        member.token = member.call("GET", "/auth/csrf").json()["csrf_token"]
        publish(owner, service_url, receipts.reference)
        exercise(owner, member, receipts)
        exercise_mcp(owner, mcp_url, mcp)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--serve-api"]:
        serve_api(*map(int, sys.argv[2:]))
    else:
        main()
