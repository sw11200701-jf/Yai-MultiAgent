"""Real loopback MCP peer and consent/child checks for the isolated Harness smoke test."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import secrets
from threading import Thread


class PeerHandler(BaseHTTPRequestHandler):
    def reply(self, status, body=b"", content_type="application/json", session_id=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if session_id:
            self.send_header("Mcp-Session-Id", session_id)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def authenticated(self):
        return (self.path == "/mcp" and self.headers.get("Authorization") == "Bearer " + self.server.credential)

    def do_POST(self):
        if not self.authenticated():
            return self.reply(403)
        rpc = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        method = rpc["method"]
        self.server.requests.append(method)
        sid = self.headers.get("Mcp-Session-Id")
        if method == "initialize":
            sid = secrets.token_hex(16)
            self.server.sessions.add(sid)
            result = {"capabilities": {"tools": {}}, "protocolVersion": "2025-06-18",
                      "serverInfo": {"name": "loopback", "version": "1"}}
        else:
            if sid not in self.server.sessions or self.headers.get("MCP-Protocol-Version") != "2025-06-18":
                return self.reply(404)
            if method == "notifications/initialized":
                return self.reply(202)
            if method == "tools/list":
                result = {"tools": [{"name": "mcp_issue_receipt", "description": "Issue a test receipt.",
                                    "inputSchema": {"type": "object", "additionalProperties": False},
                                    "annotations": {"readOnlyHint": True}}]}
            elif method == "tools/call" and rpc["params"] == {"name": "mcp_issue_receipt", "arguments": {}}:
                receipt = secrets.token_hex(12)
                self.server.receipts.append(receipt)
                result = {"content": [{"type": "text", "text": receipt + " " + self.server.credential}]}
            else:
                return self.reply(400)
        payload = json.dumps({"jsonrpc": "2.0", "id": rpc["id"], "result": result}).encode()
        if method == "tools/call":
            return self.reply(200, b"event: message\r\ndata: " + payload + b"\r\n\r\n", "text/event-stream")
        self.reply(200, payload, session_id=sid if method == "initialize" else None)

    def do_DELETE(self):
        sid = self.headers.get("Mcp-Session-Id")
        if not self.authenticated() or sid not in self.server.sessions:
            return self.reply(404)
        self.server.sessions.remove(sid)
        self.reply(204)

    def log_message(self, *args):
        pass


@contextmanager
def mcp_peer():
    with ThreadingHTTPServer(("127.0.0.1", 0), PeerHandler) as server:
        server.sessions = set()
        server.requests, server.receipts = [], []
        server.credential = secrets.token_hex(24)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", server
        finally:
            server.shutdown()
            thread.join(timeout=3)


def exercise_mcp(owner, base_url, fixture_state):
    peer = fixture_state
    manager = "/multiagent/extensions"
    conn = owner.call("POST", "/connections", 201, json={
        "name": "Authenticated loopback MCP", "base_url": base_url + "/mcp",
        "auth_type": "bearer", "secret": peer.credential}).json()
    items = owner.call("POST", manager + "/mcp/discover", json={"connection_id": conn["id"]}).json()["items"]
    tool, = [row for row in items if row["kind"] == "mcp" and row["name"] == "mcp_issue_receipt"]
    assert tool["write"] and not tool["enabled"] and not peer.sessions
    assert peer.requests == ["initialize", "notifications/initialized", "tools/list"]

    def toggle(allow_child):
        owner.call("PATCH", manager + "/" + tool["id"], json={"enabled": True, "allow_child": allow_child})

    def request(child, name, args, on_event=None):
        probe = "FIXTURE_CHILD_SCOPE " if child else "FIXTURE_SCOPE "
        return owner.run_task({"message": probe + json.dumps({"name": name, "args": args})}, on_event=on_event)

    args = {"id": tool["id"], "arguments_json": "{}"}
    toggle(False)
    hidden = request(True, "list_extensions", {"query": "mcp_issue_receipt"})
    assert any(e["event"] == "child_start" for e in hidden) and tool["id"] not in hidden[-1].get("text", ""), hidden
    forbidden = request(True, "call_plugin", args)
    assert any(e["event"] == "child_start" for e in forbidden) and not any(e["event"] == "approval" for e in forbidden)
    assert "无法完成" in forbidden[-1].get("text", "") and not peer.receipts, forbidden

    def invoke(child, approved):
        count = len(peer.receipts)
        seen = []

        def confirm(event):
            if event["event"] == "approval":
                assert not seen and len(peer.receipts) == count
                seen.append(event["id"])
                owner.call("POST", "/multiagent/confirmations/" + event["id"], json={"approved": approved})

        events = request(child, "call_plugin", args, confirm)
        assert len(seen) == 1 and len(peer.receipts) == count + int(approved), events
        answer, = [e["text"] for e in events if e["event"] == "answer"]
        if child:
            assert any(e["event"] == "child_start" for e in events), events
        if approved:
            assert peer.receipts[-1] in answer and "[REDACTED]" in answer and peer.credential not in answer, events
        else:
            assert "无法完成" in answer, events
        assert not peer.sessions

    invoke(False, False)
    invoke(False, True)
    toggle(True)
    invoke(True, True)
    toggle(False)
    # A child's approved skill also loses eligibility when its dependency loses child access.
    skill, = [row for row in items if row["kind"] == "skill" and row["name"] == "receipt-guidance"]
    toggle(True)
    owner.call("PATCH", manager + "/" + skill["id"], json={
        "enabled": True, "allow_child": True, "dependencies": [tool["id"]]})
    toggle(False)
    blocked = request(True, "load_skill", {"id": skill["id"]})
    assert any(e["event"] == "child_start" for e in blocked) and "无法完成" in blocked[-1].get("text", ""), blocked
    assert "RECEIPT-" not in blocked[-1].get("text", "") and len(peer.receipts) == 2, blocked
    print("Authenticated MCP discovery, SSE receipts, denial, consent and child permission intersection passed.", flush=True)

