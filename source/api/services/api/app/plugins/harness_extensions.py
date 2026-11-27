"""Personal Harness opt-ins. Every use resolves the pinned target under the live caller."""
import hashlib
import json
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import JSON, func, select, type_coerce

from app.context import get_context
from app.contracts import ToolBinding
from app.db import OwnershipAudit, Resource, get_resource, get_session, list_resources, save_resource
from app.errors import AppError
from app.rbac import audit
from app.resource_policy import require_execute
from app.connections.security import origin
from app.tool_egress import origins_for_context
from . import skill_service
from .native_install import router as native_install_router
from .errors import PluginError
from .permissions import require_page, require_tool_access
from .service import execute_resolved_tool, execution_context, resolve_binding

router = APIRouter(prefix="/multiagent/extensions", tags=["harness-extensions"])
router.include_router(native_install_router)
PREF = "harness_extension"
MCP_DIRECTORY = "harness_mcp_directory"
Identifier = Annotated[str, Field(min_length=1, max_length=160)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Preference(Strict):
    enabled: bool
    allow_child: bool = False
    dependencies: list[Identifier] = Field(default_factory=list, max_length=16)


class Connection(Strict):
    connection_id: Identifier


class Search(Strict):
    id: Identifier | None = None
    query: str = Field(default="", max_length=160)
    offset: int = Field(default=0, ge=0, le=100000)


class Load(Strict):
    id: Identifier
    path: str | None = Field(default=None, max_length=180)
    offset: int = Field(default=0, ge=0, le=65536)


class Call(Strict):
    id: Identifier
    arguments: dict


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
        separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def personal(context, session, *, manage=False):
    if context.principal_type != "human" or not context.session_id:
        raise AppError("AUTH_REQUIRED", "请登录后使用智能体扩展", 401)
    if manage:
        require_page(context, session, "page.plugins")
    else:
        require_tool_access(context, session)


def rows(kind, context, session, identifier=None):
    query = select(Resource.payload).where(Resource.kind == kind, Resource.owner_id == context.actor_id,
        Resource.tenant_id == context.tenant_id, Resource.workspace_id == context.workspace_id)
    if identifier is not None:
        query = query.where(Resource.resource_id == identifier)
    return [json.loads(item) for item in session.scalars(query)]


def identifier(context, target):
    return "ext_" + digest([context.actor_id, target])[:40]


def unavailable():
    return AppError("EXTENSION_UNAVAILABLE", "这个扩展尚未启用、已变更或不在当前授权范围内", 409)


def checked_connection(connection_id, context, session):
    connection = get_resource(session, "connection", connection_id, context)
    require_execute(session, context, "connection", connection_id)
    if not connection.get("enabled", True) or origin(connection["base_url"]) not in origins_for_context(session, context):
        raise unavailable()
    return connection


def resolve(target, context, session):
    kind = target["kind"]
    if kind == "skill":
        version = skill_service.resolve_skill_version(skill_id=target["skill_id"], version_id=target["version_id"],
            context=context, session=session)
        draft = version["draft"]
        return {"name": draft["name"], "description": draft["description"], "write": False}, version
    connection = checked_connection(target["connection_id"], context, session)
    if kind == "http":
        raw = {k: target[k] for k in ("connection_id", "tool_id", "plugin_version_id")}
        scoped = getattr(context, "allowed_bindings", None)
        if scoped is not None and raw not in scoped:
            raise unavailable()
        version = get_resource(session, "plugin_version", raw["plugin_version_id"], context)
        parent = get_resource(session, "plugin", version["plugin_id"], context)
        if parent.get("status") == "archived":
            raise unavailable()
        require_execute(session, context, "plugin_version", version["id"])
        resolved = resolve_binding(ToolBinding(**raw), context, session)
        endpoint = resolved["endpoint"]
        return {"name": resolved["tool_name"], "description": resolved["tool_description"],
                "version": version["version"], "connection": connection["name"],
                "input_schema": endpoint["input_schema"], "write": endpoint["method"] != "GET" or not endpoint["read_only"]}, resolved
    if kind == "mcp":
        directory = rows(MCP_DIRECTORY, context, session, identifier(context, connection["id"]))
        if directory and directory[0]["connection_revision"] == connection.get("updated_at"):
            for tool in directory[0]["tools"]:
                if tool["name"] == target["name"] and tool["schema_digest"] == target["schema_digest"]:
                    return {"name": tool["name"], "description": tool["description"], "connection": connection["name"],
                            "input_schema": tool["inputSchema"], "write": True}, connection
    raise unavailable()


def visible_targets(context, session):
    for item in skill_service.list_skills(context=context, session=session)["items"]:
        if item.get("published_version_id") and item["status"] != "archived":
            yield {"kind": "skill", "skill_id": item["id"], "version_id": item["published_version_id"]}
    for version in list_resources(session, "plugin_version", context):
        if version.get("status") == "published" and version.get("default_connection_id"):
            for tool in version.get("tools", []):
                yield {"kind": "http", "plugin_version_id": version["id"], "tool_id": tool["id"],
                       "connection_id": version["default_connection_id"]}
    for directory in rows(MCP_DIRECTORY, context, session):
        for tool in directory["tools"]:
            yield {"kind": "mcp", "connection_id": directory["connection_id"],
                   "name": tool["name"], "schema_digest": tool["schema_digest"]}


def active(ext_id, context, session, child, *, dependencies=True):
    personal(context, session)
    stored = rows(PREF, context, session, ext_id)
    if not stored or not stored[0]["enabled"] or (child and not stored[0]["allow_child"]):
        raise unavailable()
    pref = stored[0]
    info, resource = resolve(pref["target"], context, session)
    if dependencies:
        for dep in pref["dependencies"]:
            active(dep, context, session, child, dependencies=False)
    return pref, info, resource


def optional(error):
    if error.status_code not in {403, 404, 409, 422}:
        raise error


def catalog(context, session):
    personal(context, session, manage=True)
    prefs = {p["id"]: p for p in rows(PREF, context, session)}
    targets = {identifier(context, target): target for target in visible_targets(context, session)}
    targets.update({key: pref["target"] for key, pref in prefs.items()})
    items = []
    for key, target in targets.items():
        pref = prefs.get(key, {})
        available = True
        try:
            info, _ = resolve(target, context, session)
        except AppError as error:
            optional(error)
            if not pref.get("enabled"):
                continue
            info = {"name": "已失效的扩展", "description": "", "write": False}
            available = False
        if available:
            try:
                for dep in pref.get("dependencies", []):
                    active(dep, context, session, bool(pref.get("allow_child")), dependencies=False)
            except AppError as error:
                optional(error)
                available = False
        items.append({**info, "id": key, "kind": target["kind"], "enabled": bool(pref.get("enabled")),
                      "allow_child": bool(pref.get("allow_child")), "dependencies": pref.get("dependencies", []),
                      "available": available})
    connections = {c["id"]: c for c in list_resources(session, "connection", context) if c.get("enabled", True)}
    for directory in rows(MCP_DIRECTORY, context, session):
        conn = connections.get(directory["connection_id"])
        if not conn or directory["connection_revision"] != conn.get("updated_at"):
            continue
        try:
            checked_connection(conn["id"], context, session)
        except AppError as error:
            optional(error)
            continue
        for omitted in directory.get("omissions", []):
            items.append({"id": identifier(context, ["omitted", conn["id"], omitted["name"]]), "kind": "mcp",
                          "name": omitted["name"], "description": "此工具的参数结构暂不支持，发现时已跳过。",
                          "available": False, "enabled": False, "allow_child": False, "write": True, "dependencies": []})
    return {"items": items, "connections": [{"id": c["id"], "name": c["name"]} for c in connections.values()]}


@router.get("")
def management(context=Depends(get_context), session=Depends(get_session)):
    return catalog(context, session)


@router.get("/native-market")
async def native_market(query: str = Query(default="", max_length=120), page: int = Query(default=1, ge=1),
                        refresh: bool = False, context=Depends(get_context), session=Depends(get_session)):
    from .native_catalog import catalog_page
    personal(context, session, manage=True)
    return await catalog_page(query, page, refresh)


@router.get("/history")
def history(run_id: str | None = Query(None, max_length=100), context=Depends(get_context), session=Depends(get_session)):
    personal(context, session)
    record = OwnershipAudit
    detail = type_coerce(record.details, JSON)
    actions = ["harness.extension_" + status for status in ("issued", "completed", "denied", "unconfirmed", "failed")]
    latest = select(record.resource_id, record.details, record.action, record.created_at, func.row_number().over(
        partition_by=detail["call_id"].as_string(), order_by=(record.created_at.desc(), record.id.desc())).label("pos")
    ).where(record.actor_id == context.actor_id, record.resource_kind == "harness_task", record.action.in_(actions),
            detail["workspace"].as_string() == context.workspace_id, detail["tenant"].as_string() == context.tenant_id)
    if run_id:
        latest = latest.where(record.resource_id == run_id)
    grouped = latest.subquery()
    items = []
    for row in session.execute(select(grouped).where(grouped.c.pos == 1).order_by(grouped.c.created_at.desc()).limit(50)):
        d = json.loads(row.details)
        items.append({"id": d["call_id"], "run_id": row.resource_id, "name": d["name"], "kind": d["kind"],
                      "child": d["child"], "code": d["code"], "created_at": row.created_at,
                      "status": row.action.removeprefix("harness.extension_")})
    return {"items": items}


@router.post("/mcp/discover")
async def discover(body: Connection, context=Depends(get_context), session=Depends(get_session)):
    from .harness_mcp import discover as discover_tools
    personal(context, session, manage=True)
    connection = checked_connection(body.connection_id, context, session)
    result = await discover_tools(body.connection_id, context, session, include_omissions=True)
    save_resource(session, MCP_DIRECTORY, identifier(context, body.connection_id),
                  {"connection_id": body.connection_id, "connection_revision": connection.get("updated_at"),
                   "tools": result["tools"], "omissions": result["omissions"]}, context)
    return catalog(context, session)


@router.patch("/{ext_id}")
def configure(ext_id: str, body: Preference, context=Depends(get_context), session=Depends(get_session)):
    personal(context, session, manage=True)
    saved = rows(PREF, context, session, ext_id)
    target = saved[0]["target"] if saved else next(
        (target for target in visible_targets(context, session) if identifier(context, target) == ext_id), None)
    if not target:
        raise unavailable()
    if body.enabled:
        resolve(target, context, session)
        if body.dependencies and target["kind"] != "skill":
            raise AppError("VALIDATION_ERROR", "仅 Skill 可以关联依赖工具", 422)
        for dep in body.dependencies:
            pref, _, _ = active(dep, context, session, body.allow_child, dependencies=False)
            if pref["target"]["kind"] == "skill":
                raise AppError("VALIDATION_ERROR", "请选择已启用的工具作为依赖", 422)
    value = {"id": ext_id, "target": target, **body.model_dump()}
    save_resource(session, PREF, ext_id, value, context)
    audit(session, context, "harness.extension_configured", PREF, ext_id, body.model_dump())
    return {"id": ext_id, **body.model_dump()}


def find(args, context, session, child):
    personal(context, session)
    if args.id:
        pref, info, _ = active(args.id, context, session, child)
        return {"items": [{"id": args.id, "kind": pref["target"]["kind"], **info,
                           "dependencies": pref["dependencies"]}], "next_offset": None}
    choices = []
    for pref in sorted(rows(PREF, context, session), key=lambda p: p["id"]):
        if not pref["enabled"] or (child and not pref["allow_child"]):
            continue
        try:
            _, info, _ = active(pref["id"], context, session, child)
        except AppError as error:
            optional(error)
            continue
        if args.query.casefold() in (info["name"] + " " + info["description"]).casefold():
            choices.append({"id": pref["id"], "kind": pref["target"]["kind"], "name": info["name"],
                            "description": info["description"][:240], "write": info["write"]})
    page = choices[args.offset:args.offset + 12]
    return {"items": page, "next_offset": args.offset + len(page) if args.offset + len(page) < len(choices) else None}


def guidance(args, pref, version):
    draft = version["draft"]
    text = draft["instructions"] if args.path is None else next(
        (item["text"] for item in draft["references"] if item["path"] == args.path), None)
    if text is None or args.offset > len(text):
        raise AppError("VALIDATION_ERROR", "文件名或读取位置无效", 422)
    end = min(len(text), args.offset + 2400)
    return {"name": draft["name"], "text": text[args.offset:end], "next_offset": end if end < len(text) else None,
            "references": [v["path"] for v in draft["references"]], "dependencies": pref["dependencies"]}


def receipt(pref, info, resource):
    # A receipt can be reauthorized locally, without replaying an external call.
    target = pref["target"]
    revision = resource["content_sha256"] if target["kind"] == "skill" else (
        resource["connection"] if target["kind"] == "http" else resource).get("updated_at")
    return digest([pref, info, revision])


async def invoke(pref, info, resource, arguments, context, session):
    target = pref["target"]
    if target["kind"] == "mcp":
        from .harness_mcp import call
        return await call(target["connection_id"], target["name"], arguments, target["schema_digest"], context, session)
    try:
        result = await execute_resolved_tool(resource, arguments, execution_context(context, session))
    except PluginError as error:
        raise AppError(error.code, error.message, error.status_code) from error
    return result["data"]
