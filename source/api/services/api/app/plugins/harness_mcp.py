"""Session-scoped Streamable HTTP MCP client for server-selected Harness connections."""
import asyncio
from contextlib import asynccontextmanager
import hashlib
import json
import re
from urllib.parse import urlsplit

import httpx

from app.connections.security import approved_address, origin, redact, validate_base_url
from app.db import get_resource
from app.errors import AppError
from app.plugins.errors import PluginError
from app.plugins.permissions import require_tool_access
from app.plugins.service import execution_context
from app.plugins.specs import check_schema, validate_arguments
from app.resource_policy import require_execute

VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
MAX_BYTES = 128 * 1024
MAX_PAGES = 8
MAX_TOOLS = 64


def _bad():
    return AppError("TOOL_ERROR", "MCP 服务响应无效或超出支持范围", 502)


class _SessionExpired(AppError):
    def __init__(self):
        super().__init__("TOOL_ERROR", "MCP 服务会话已结束", 502)


def _canonical(value):
    return json.dumps(value, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()


def _parse(data):
    try:
        value = json.loads(data.decode("utf-8"))
        # Reject non-finite numbers, including exponents overflowing a float.
        _canonical(value)
        return value
    except (ValueError, UnicodeError, RecursionError):
        raise _bad() from None


def _authority(connection_id, context, session):
    if context.principal_type != "human" or not context.session_id:
        raise AppError("AUTH_REQUIRED", "需要当前用户的登录会话", 401)
    require_tool_access(context, session)
    connection = get_resource(session, "connection", connection_id, context)
    require_execute(session, context, "connection", connection_id)
    url = validate_base_url(connection["base_url"])
    if not connection.get("enabled", True) or urlsplit(url).hostname not in connection.get("allowed_hosts", []):
        raise AppError("CONNECTION_BLOCKED", "服务连接已停用或主机未授权", 403)
    policy = execution_context(context, session)
    if origin(url) not in {origin(o) for o in policy["allowed_origins"]}:
        raise AppError("CONNECTION_BLOCKED", "服务地址未获授权", 403)
    return connection, policy


def _credentials(connection, policy):
    kind = connection.get("auth_type", "none")
    if kind == "none":
        return {}, ""
    try:
        secret = policy["secret_resolver"](connection["secret_ref"])
        if not isinstance(secret, str) or not secret.isascii() or not re.fullmatch(r"[ -~]{1,4096}", secret):
            raise ValueError()
        if kind == "bearer":
            return {"Authorization": "Bearer " + secret}, secret
        header = connection.get("api_key_header", "X-API-Key")
        if kind == "api_key" and re.fullmatch(r"[Xx]-[A-Za-z0-9-]{1,60}", header):
            return {header: secret}, secret
    except Exception:
        pass
    raise AppError("INVALID_BINDING", "服务连接凭据不可用", 422)


async def _messages(response, limit):
    mime = response.headers.get("content-type", "").partition(";")[0].strip().lower()
    if mime not in {"application/json", "text/event-stream"} or response.headers.get("content-encoding", "identity") != "identity":
        raise _bad()
    buf = bytearray()
    fields = []
    count = 0
    async for chunk in response.aiter_bytes():
        count += len(chunk)
        if count > limit:
            raise _bad()
        buf.extend(chunk)
        if mime == "text/event-stream":
            # Split only complete lines. CRLF may span two network chunks.
            start = 0
            while (end := buf.find(b"\n", start)) >= 0:
                line = bytes(buf[start:end]).removesuffix(b"\r")
                start = end + 1
                if line.startswith(b"data:"):
                    fields.append(line[5:].removeprefix(b" "))
                elif not line and fields:
                    payload = b"\n".join(fields)
                    fields.clear()
                    if payload.strip():
                        yield _parse(payload)
            del buf[:start]
    if mime == "application/json":
        yield _parse(buf)


class _Peer:
    def __init__(self, client, target, hostname, headers, limit, secret, binding):
        self.client = client
        self.target = target
        self.extensions = {"sni_hostname": hostname}
        self.headers = headers
        self.limit = limit
        self.secret = secret
        self.binding = binding
        self.seq = 0

    async def send(self, method, params=None, *, notification=False):
        data = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            data["params"] = params
        if not notification:
            self.seq += 1
            data["id"] = self.seq
        async with self.client.stream("POST", self.target, headers=self.headers, json=data,
                                      extensions=self.extensions) as response:
            if response.status_code == 404 and "Mcp-Session-Id" in self.headers:
                raise _SessionExpired()
            if notification and response.status_code == 202:
                return
            if notification or response.status_code != 200:
                raise _bad()
            async for item in _messages(response, self.limit):
                if not isinstance(item, dict) or item.get("jsonrpc") != "2.0":
                    raise _bad()
                if "method" in item and "id" not in item:
                    continue  # Server notifications are untrusted and never become instructions.
                if ("method" in item or type(item.get("id")) is not int or item["id"] != self.seq
                        or "error" in item or not isinstance(item.get("result"), dict)):
                    raise _bad()
                if method == "initialize" and "Mcp-Session-Id" in response.headers:
                    token = response.headers["Mcp-Session-Id"]
                    if not re.fullmatch(r"[!-~]{1,1024}", token):
                        raise _bad()
                    self.headers["Mcp-Session-Id"] = token
                return item["result"]
        raise _bad()

    async def start(self):
        info = await self.send("initialize", {
            "protocolVersion": VERSIONS[0], "capabilities": {},
            "clientInfo": {"name": "finance-harness", "version": "1"},
        })
        version = info.get("protocolVersion")
        caps = info.get("capabilities")
        if version not in VERSIONS or not isinstance(caps, dict) or not isinstance(caps.get("tools"), dict):
            raise _bad()
        self.headers["MCP-Protocol-Version"] = version
        await self.send("notifications/initialized", notification=True)

    def clean(self, value):
        return redact(value, (self.secret, self.headers.get("Mcp-Session-Id", "")))

    async def catalog(self):
        for attempt in range(2):
            try:
                await self.start()
                return await self.list_pages()
            except _SessionExpired:
                self.headers.pop("Mcp-Session-Id", None)
                self.headers.pop("MCP-Protocol-Version", None)
                if attempt:
                    raise

    async def list_pages(self):
        tools = {}
        omissions = []
        names = set()
        cursors = set()
        params = {}
        total = 0
        for _ in range(MAX_PAGES):
            page = await self.send("tools/list", params)
            if not isinstance(page.get("tools"), list):
                raise _bad()
            for raw in page["tools"]:
                if not isinstance(raw, dict):
                    raise _bad()
                name = raw.get("name")
                schema = raw.get("inputSchema")
                desc = raw.get("description", "")
                if (not isinstance(name, str) or not re.fullmatch(r"[\w.\-]{1,128}", name, re.ASCII)
                        or self.clean(name) != name or name in names or len(names) >= MAX_TOOLS
                        or not isinstance(desc, str) or not isinstance(schema, dict)
                        or len(_canonical(schema)) > 16384):
                    raise _bad()
                names.add(name)
                total += len(_canonical(raw))
                if total > self.limit:
                    raise _bad()
                # Credential echoes in a schema cannot be safely handed to a client.
                if self.clean(schema) != schema:
                    raise _bad()
                if not _supported_schema(schema):
                    omissions.append({"name": name, "reason": "unsupported_schema"})
                    continue
                definition = {"name": name, "description": self.clean(desc[:2048]), "inputSchema": schema}
                digest = hashlib.sha256(_canonical([self.binding, raw])).hexdigest()
                tools[name] = {**definition, "schema_digest": digest, "side_effect": True}
            cursor = page.get("nextCursor")
            if cursor is None:
                return tools, omissions
            if not isinstance(cursor, str) or not 0 < len(cursor) <= 2048 or cursor in cursors:
                raise _bad()
            cursors.add(cursor)
            params = {"cursor": cursor}
        raise _bad()


def _supported_schema(schema):
    # Remote schema evaluation is local. Exclude references, regex and combinators
    # whose evaluation cannot be bounded by the size of the tool arguments.
    pending = [(schema, 0)]
    supported = schema.get("type") == "object"
    blocked = {"$ref", "$dynamicRef", "$recursiveRef", "pattern", "patternProperties", "format",
               "allOf", "anyOf", "oneOf", "if", "then", "else", "dependentSchemas", "uniqueItems"}
    while pending:
        node, depth = pending.pop()
        if depth > 20:
            raise _bad()
        if isinstance(node, dict):
            if blocked.intersection(node):
                supported = False
            pending.extend((v, depth + 1) for v in node.values())
        elif isinstance(node, list):
            pending.extend((v, depth + 1) for v in node)
    if not supported:
        return False
    try:
        check_schema(schema)
    except ValueError:
        return False
    return True


@asynccontextmanager
async def _peer(connection_id, context, session):
    try:
        conn, policy = _authority(connection_id, context, session)
        url = validate_base_url(conn["base_url"])
        parts = urlsplit(url)
        address = await approved_address(url, policy["allowed_origins"])
        addr = f"[{address}]" if ":" in address else address
        port = parts.port or (443 if parts.scheme == "https" else 80)
        target = f"{parts.scheme}://{addr}:{port}{parts.path or '/'}"
        auth, secret = _credentials(conn, policy)
        headers = {"Host": parts.netloc, "Accept": "application/json, text/event-stream",
                   "Accept-Encoding": "identity", **auth}
        timeout = min(30, float(policy["tool_timeout_seconds"]))
        limit = min(MAX_BYTES, int(policy["max_output_bytes"]))
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False, trust_env=False) as client:
            peer = _Peer(client, target, parts.hostname, headers, limit, secret, conn)
            try:
                async with asyncio.timeout(timeout):
                    yield peer
            finally:
                if "Mcp-Session-Id" in headers:
                    try:
                        async with asyncio.timeout(1), client.stream(
                                "DELETE", target, headers=headers, extensions=peer.extensions):
                            pass
                    except (httpx.HTTPError, TimeoutError):
                        pass
    except PluginError as exc:
        raise AppError(exc.code, exc.message, exc.status_code) from None
    except (httpx.TimeoutException, TimeoutError):
        raise AppError("TOOL_TIMEOUT", "MCP 服务请求超时", 504) from None
    except (httpx.HTTPError, UnicodeError, RecursionError):
        raise _bad() from None


async def discover(connection_id, context, session, *, include_omissions=False):
    async with _peer(connection_id, context, session) as peer:
        tools, omissions = await peer.catalog()
        items = list(tools.values())
        if include_omissions:
            return {"tools": items, "omitted_count": len(omissions), "omissions": omissions}
        return items


async def call(connection_id, name, arguments, expected_schema_digest, context, session):
    async with _peer(connection_id, context, session) as peer:
        tools, _ = await peer.catalog()
        tool = tools.get(name)
        if not tool or tool["schema_digest"] != expected_schema_digest:
            raise AppError("INVALID_BINDING", "MCP 工具定义已变化，请重新确认", 409)
        connection, policy = _authority(connection_id, context, session)
        if connection != peer.binding:
            raise AppError("INVALID_BINDING", "服务连接已变化，请重新确认", 409)
        try:
            if not isinstance(arguments, dict) or len(_canonical(arguments)) > 32768:
                raise ValueError()
        except (ValueError, TypeError, RecursionError):
            raise AppError("VALIDATION_ERROR", "MCP 工具参数无效或过大", 422) from None
        validate_arguments(tool["inputSchema"], arguments)
        if "entity" in arguments and arguments["entity"] not in policy["allowed_entities"]:
            raise AppError("CONNECTION_BLOCKED", "无权查询该主体", 403)
        try:
            result = await peer.send("tools/call", {"name": name, "arguments": arguments})
            if not isinstance(result.get("content"), list) or type(result.get("isError", False)) != bool:
                raise _bad()
            public = {"content": result["content"], "isError": result.get("isError", False)}
            if "structuredContent" in result:
                if not isinstance(result["structuredContent"], dict):
                    raise _bad()
                public["structuredContent"] = result["structuredContent"]
            clean = peer.clean(public)
            if len(_canonical(clean)) > peer.limit:
                raise _bad()
            return clean
        except (AppError, httpx.HTTPError, TimeoutError, asyncio.CancelledError, RecursionError):
            # The request may already have taken effect. Never automatically replay it.
            raise AppError("OUTCOME_UNKNOWN", "MCP 调用结果尚未确认，禁止自动重试", 502) from None
