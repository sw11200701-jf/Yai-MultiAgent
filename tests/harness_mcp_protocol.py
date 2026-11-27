"""Protocol fixtures for the Harness MCP client. Uses an in-process HTTP transport."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "source/api/services/api"))
from app.errors import AppError
from app.plugins import harness_mcp as mcp


class MCPTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.calls = []
        self.ctx = SimpleNamespace(principal_type="human", session_id="local")
        self.conn = {"id": "demo", "enabled": True, "base_url": "https://mcp.test/api",
                     "allowed_hosts": ["mcp.test"], "auth_type": "bearer", "secret_ref": "ref1"}
        self.policy = {"allowed_origins": ["https://mcp.test"], "tool_timeout_seconds": 3,
                       "max_output_bytes": 65536, "allowed_entities": [], "secret_resolver": lambda _: "credential-123"}
        self.tool = {"name": "fetch", "description": "Query fixture",
                     "inputSchema": {"type": "object", "additionalProperties": False},
                     "annotations": {"readOnlyHint": True}}
        self.first_page = []
        self.mutate = lambda r: r
        client_cls = httpx.AsyncClient
        self.grant = self.enterContext(patch.object(mcp, "require_execute"))
        self.enterContext(patch.object(mcp, "require_tool_access"))
        self.enterContext(patch.object(mcp, "get_resource", return_value=self.conn))
        self.enterContext(patch.object(mcp, "execution_context", return_value=self.policy))
        self.dns = self.enterContext(patch.object(mcp, "approved_address", AsyncMock(return_value="192.0.2.1")))
        self.enterContext(patch.object(mcp.httpx, "AsyncClient", side_effect=lambda **kw:
            client_cls(**kw, transport=httpx.MockTransport(self.handler))))

    def handler(self, req):
        assert str(req.url) == "https://192.0.2.1/api"
        assert req.headers["host"] == "mcp.test"
        assert req.extensions["sni_hostname"] == "mcp.test"
        assert req.headers["Authorization"] == "Bearer credential-123"
        if req.method == "DELETE":
            self.calls.append("DELETE")
            assert req.headers["Mcp-Session-Id"] == "remote-session"
            return httpx.Response(204)
        rpc = json.loads(req.content)
        method = rpc["method"]
        self.calls.append(method)
        if method == "initialize":
            assert "Mcp-Session-Id" not in req.headers
            return httpx.Response(200, headers={"Mcp-Session-Id": "remote-session"}, json={
                "jsonrpc": "2.0", "id": rpc["id"], "result": {"capabilities": {"tools": {}},
                "protocolVersion": "2025-06-18"}})
        assert req.headers["Mcp-Session-Id"] == "remote-session"
        assert req.headers["MCP-Protocol-Version"] == "2025-06-18"
        if method == "notifications/initialized":
            self.assertNotIn("id", rpc)
            return httpx.Response(202)
        if method == "tools/list":
            page = {"tools": self.first_page, "nextCursor": "p2"}
            if rpc["params"].get("cursor") == "p2":
                page = {"tools": [self.tool]}
            return self.mutate(httpx.Response(200, json={"jsonrpc": "2.0", "id": rpc["id"], "result": page}))
        assert method == "tools/call"
        reply = {"jsonrpc": "2.0", "id": rpc["id"], "result": {
            "content": [{"type": "text", "text": "value credential-123 remote-session"}],
            "structuredContent": {"token": "private"}}}
        event = 'data: {"jsonrpc":"2.0","method":"notifications/progress"}\r\n\r\n'
        return self.mutate(httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                           text="id: a\ndata:\n\n" + event + "data: " + json.dumps(reply) + "\r\n\r\n"))

    async def catalog(self):
        return await mcp.discover("demo", self.ctx, None)

    async def invoke(self, digest, args=None):
        return await mcp.call("demo", "fetch", args or {}, digest, self.ctx, None)

    async def test_call_json_sse_and_sessions(self):
        tool, = await self.catalog()
        self.assertTrue(tool["side_effect"])
        value = await self.invoke(tool["schema_digest"])
        self.assertEqual(value, {"isError": False, "content": [{"type": "text", "text": "value [REDACTED] [REDACTED]"}],
                                 "structuredContent": {"token": "[REDACTED]"}})
        lifecycle = ["initialize", "notifications/initialized", "tools/list", "tools/list"]
        self.assertEqual(self.calls, lifecycle + ["DELETE"] + lifecycle + ["tools/call", "DELETE"])

    async def test_binding_drift_and_invalid_arguments(self):
        tool, = await self.catalog()
        with self.assertRaises(AppError) as invalid:
            await self.invoke(tool["schema_digest"], {"x": 1})
        self.assertEqual(invalid.exception.status_code, 422)
        self.conn["secret_ref"] = "changed"
        with self.assertRaises(AppError) as drift:
            await self.invoke(tool["schema_digest"])
        self.assertEqual(drift.exception.status_code, 409)
        self.assertNotIn("tools/call", self.calls)

    async def test_mixed_catalog_and_unsupported_revision(self):
        unsupported = {"type": "object", "properties": {"nested": {"$ref": "#/$defs/input"}}}
        self.first_page = [{"name": "nested", "inputSchema": unsupported}]
        report = await mcp.discover("demo", self.ctx, None, include_omissions=True)
        self.assertEqual(report["omissions"], [{"name": "nested", "reason": "unsupported_schema"}])
        self.assertEqual(report["omitted_count"], 1)
        tool, = report["tools"]
        self.assertEqual(await self.catalog(), [tool])
        digest = tool["schema_digest"]
        self.assertFalse((await self.invoke(digest))["isError"])
        self.tool["inputSchema"] = unsupported
        with self.assertRaises(AppError) as drift:
            await self.invoke(digest)
        self.assertEqual(drift.exception.code, "INVALID_BINDING")
        self.assertEqual(self.calls.count("tools/call"), 1)

    async def test_omissions_still_enforce_duplicate_and_count_limits(self):
        invalid = {"name": "fetch", "inputSchema": {"type": "object", "oneOf": []}}
        self.first_page = [invalid]
        with self.assertRaises(AppError):
            await self.catalog()
        self.first_page = [{**invalid, "name": f"skipped-{i}"} for i in range(mcp.MAX_TOOLS)]
        with self.assertRaises(AppError):
            await self.catalog()

    async def test_egress_and_acl_before_dns(self):
        self.grant.side_effect = AppError("EXECUTE_DENIED", "拒绝", 403)
        with self.assertRaises(AppError):
            await self.catalog()
        self.grant.side_effect = None
        self.policy["allowed_origins"] = ["https://mcp.test:444"]
        with self.assertRaises(AppError):
            await self.catalog()
        self.dns.assert_not_awaited()
        self.assertEqual(self.calls, [])

    async def test_output_limit_and_repeated_cursor(self):
        self.policy["max_output_bytes"] = 32
        with self.assertRaises(AppError):
            await self.catalog()
        self.policy["max_output_bytes"] = 65536
        def repeat(response):
            obj = response.json()
            obj["result"]["nextCursor"] = "p2"
            return httpx.Response(200, json=obj)
        self.mutate = repeat
        with self.assertRaises(AppError):
            await self.catalog()
        self.assertEqual(self.calls.count("tools/list"), 2)

    async def test_no_replay_after_call_failure(self):
        tool, = await self.catalog()
        self.mutate = lambda response: httpx.Response(502, text="credential-123") if self.calls[-1] == "tools/call" else response
        with self.assertRaises(AppError) as failed:
            await self.invoke(tool["schema_digest"])
        self.assertEqual(failed.exception.code, "OUTCOME_UNKNOWN")
        self.assertNotIn("credential", str(failed.exception))
        self.assertEqual(self.calls.count("tools/call"), 1)

    async def test_expired_discovery_session_starts_again(self):
        def expire_once(response):
            return httpx.Response(404) if self.calls.count("tools/list") == 1 else response

        self.mutate = expire_once
        tool, = await self.catalog()
        self.assertEqual(tool["name"], "fetch")
        self.assertEqual(self.calls.count("initialize"), 2)
        self.assertNotIn("tools/call", self.calls)


if __name__ == "__main__":
    unittest.main()
