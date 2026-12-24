"""Discover and use resources as the current caller through the product policies."""
import asyncio
import json
import re
from decimal import Decimal
from typing import Literal

from pydantic import Field, ValidationError

from app.agents.model_adapter import model_status
from app.agents.service import get_agent_config
from app.auth_models import RunAuthorization
from app.contracts import RunCreate
from app.data_access import ControlledQuery, _column_policy, filter_rows
from app.db import SessionLocal, get_resource, list_resources
from app.errors import AppError
from app.execution.api import project_run
from app.knowledge import database_service as database
from app.knowledge import service as knowledge
from app.knowledge.schemas import StrictModel
from app.resource_policy import directory, require_execute
from app.runner.graph import TRIGGERS
from app.runner.service import scheduler


class Find(StrictModel):
    kind: Literal["knowledge", "dataset", "table", "agent"]
    query: str = Field(default="", max_length=160)
    offset: int = Field(default=0, ge=0, le=100000)


class Search(StrictModel):
    query: str = Field(min_length=1, max_length=500)
    library_id: str | None = Field(default=None, max_length=160)


class Table(StrictModel):
    kind: Literal["dataset", "table"]
    id: str = Field(min_length=1, max_length=160)
    version_id: str | None = Field(default=None, max_length=160)


class Query(Table):
    query: ControlledQuery


class AgentCall(StrictModel):
    agent_id: str = Field(min_length=1, max_length=160)
    version_id: str = Field(min_length=1, max_length=160)
    prompt: str = Field(min_length=1, max_length=3000)


ARGUMENTS = {
    "find_resources": Find, "search_knowledge": Search, "inspect_table": Table,
    "query_table": Query, "run_agent": AgentCall,
}


class TableBindings:
    """Keep table identities and versions separate from document citations.

    A binding is only a hint from a successful read in this turn. Every
    operation still goes through published_target and the caller's ACL.
    """
    def __init__(self, message):
        self.kinds = {}
        self.schemas = {}
        self.whole = bool(re.search(r"不(?:做|用|要|加|需要)?(?:任何)?筛选|不(?:做|要)?过滤|不设筛选|无筛选|without filters", message, re.I))

    def observe(self, tool, args, value):
        if tool == "find_resources" and args["kind"] in {"dataset", "table"}:
            for row in value["items"]:
                self.kinds.setdefault(row["id"], set()).add(args["kind"])
        if tool == "inspect_table":
            self.schemas[(args["kind"], args["id"])] = (value["version_id"], {f["name"] for f in value["fields"]})

    def bind(self, tool, args):
        if tool not in {"inspect_table", "query_table"}:
            return args
        key = args.get("id")
        if not isinstance(key, str) or not isinstance(args.get("kind"), str):
            raise AppError("TABLE_INPUT_INVALID", "请用查表结果中的 kind 和 id 指定表格。")
        kinds = self.kinds.get(key, set())
        if len(kinds) == 1 and args["kind"] in {"table", "dataset"}:
            args = {**args, "kind": next(iter(kinds))}
        schema = self.schemas.get((args["kind"], key))
        if schema:
            if args.get("version_id") not in (None, schema[0]):
                raise AppError("TABLE_INPUT_INVALID", "表版本与本轮查到的字段版本不一致。请核对所选表格。")
            args = {**args, "version_id": schema[0]}
        if tool == "query_table":
            try:
                query = Query.model_validate(args).query
            except ValidationError:
                raise AppError("TABLE_INPUT_INVALID", "查询结构无效，请使用字段原名和结构化查询。") from None
            if self.whole and query.filters:
                raise AppError("TABLE_INPUT_INVALID", "本次明确要求不筛选，不能添加额外筛选条件。")
            if schema:
                used = set(query.select or ()) | set(query.group_by)
                used.update(c.field for c in query.filters)
                used.update(c.field for c in query.aggregates if c.field)
                if not used.issubset(schema[1]):
                    raise AppError("TABLE_INPUT_INVALID", "所选字段与本轮可用字段不符，请使用 inspect_table 返回的字段原名。")
        return args


def project_answer(receipt, run):
    """Only the admitted run can supply the user's business answer and ID."""
    if run["id"] != receipt["run_id"]:
        raise AppError("HARNESS_SCOPE_CHANGED", "本次运行回执不匹配，已停止显示结果。", 409)
    status = run["status"]
    if status == "succeeded":
        outputs = run.get("outputs") or {}
        result = outputs.get("text") if isinstance(outputs, dict) else None
        if not isinstance(result, str) or not result.strip():
            result = json.dumps(outputs, ensure_ascii=False, indent=2) if outputs else "本次运行没有返回可显示的内容。"
        if len(result) > 11000:
            result = result[:11000] + "\n…请在本次运行中查看完整结果。"
        return result.strip()
    if status in {"queued", "running", "resuming"}:
        note = "运行仍在进行，请通过本次运行查看进度。"
    elif status == "outcome_unknown":
        note = "本次运行未完成确认，结果待核实。请先查询原运行，不要重复提交。"
    elif status in {"paused", "waiting_approval"}:
        note = "本次运行未完成，正在等待人工处理。"
    else:
        note = "本次运行未完成，请在本次运行中查看具体原因。"
    return f"{note}\n运行编号 {run['id']}"


def authorized_agents(session, context, *, text_graph_check=None):
    if "resources.execute" not in context.permissions:
        return []
    allowed = {item["id"]: item for item in directory(session, context, "agent")
               if item["access"]["read"] and item["access"]["execute"]}
    latest = {}
    for version in list_resources(session, "agent_version", context):
        agent_id = version["agent_id"]
        if agent_id in allowed and version.get("status") == "published":
            if agent_id not in latest or version["version"] > latest[agent_id]["version"]:
                latest[agent_id] = version
    result = []
    for agent_id, version in latest.items():
        accepts_text = True
        try:
            config = get_agent_config(agent_id=agent_id, agent_version_id=version["id"], context=context, session=session)
            if config.get("skill_bindings"):
                continue
            if workflow := config.get("main_workflow_id"):
                require_execute(session, context, "workflow", workflow)
                snapshot = config.get("_workflow_snapshot") or get_resource(session, "workflow", workflow, context)
                triggers = {node["type"] for node in snapshot.get("nodes", [])} & TRIGGERS
                accepts_text = not triggers or "trigger_text" in triggers
            else:
                model_id = config.get("model_config_id")
                if not model_id or not model_status(context=context, session=session, config_id=model_id)["configured"]:
                    continue
            if text_graph_check is not None:
                # Automatic matching must not turn a text task into an external
                # action. Explicit agent invocation retains its existing rules.
                if (config.get("bindings") or config.get("document_tools")
                        or (config.get("input_schema") or {}).get("required")
                        or (workflow and not text_graph_check(snapshot))):
                    accepts_text = False
            for binding in config.get("bindings", []):
                require_execute(session, context, "plugin_version", binding["plugin_version_id"])
        except AppError as error:
            if error.status_code >= 500 and error.code != "MODEL_NOT_CONFIGURED":
                raise
            continue
        result.append({"id": agent_id, "version_id": version["id"], "name": str(allowed[agent_id]["name"])[:160],
                       "description": str(config.get("description", ""))[:250], "accepts_text": accepts_text})
    return sorted(result, key=lambda item: (item["name"], item["id"]))


def knowledge_libraries(session, context):
    knowledge.require_knowledge(context, session)
    return [value for value in list_resources(session, "knowledge_base", context) if value.get("status") == "active"]


def active_library(library_id, context, session):
    if knowledge.library(library_id, context, session).get("status") != "active":
        knowledge.missing()


def published_target(kind, identifier, requested_version, context, session):
    if kind == "dataset":
        root = knowledge.entry("knowledge_dataset", identifier, context, session)
        active_library(root["knowledge_base_id"], context, session)
    else:
        root = database.root("data_table", identifier, context, session)
        if root.get("legacy_kind"):
            active_library(root["knowledge_base_id"], context, session)
        elif database.root("database", root["database_id"], context, session).get("status") != "active":
            knowledge.missing()
    current = root.get("published_version_id")
    if root.get("status") != "published" or not current or requested_version not in (None, current):
        knowledge.missing()
    if kind == "dataset":
        version = knowledge.published_version(root, context, session, current)
        policy = knowledge.version_decision(version, root, context, session)
    else:
        version, policy = database.checked_version(root, current, context, session)
    return version, policy


def find(args, context, session):
    if args.kind == "agent":
        values = authorized_agents(session, context)
    elif args.kind == "knowledge":
        values = knowledge_libraries(session, context)
    elif args.kind == "dataset":
        knowledge.require_knowledge(context, session)
        values = list_resources(session, "knowledge_dataset", context)
    else:
        values = []
        for item in database.databases(context=context, session=session)["items"]:
            try:
                values.extend(database.tables(database_id=item["id"], context=context, session=session)["items"])
            except AppError as error:
                if error.status_code not in (403, 404):
                    raise
    term = args.query.casefold().strip()
    selected = [value for value in values if term in str(value.get("name", "")).casefold()]
    if args.kind in {"dataset", "table"}:
        visible = []
        for item in selected:
            try:
                published_target(args.kind, item["id"], None, context, session)
            except AppError as error:
                if error.status_code in (403, 404, 409) or error.code == "NOT_PUBLISHED":
                    continue
                raise
            visible.append(item)
        selected = visible
    page = selected[args.offset:args.offset + 12]
    return {
        "items": page if args.kind == "agent" else [
            {"id": item["id"], "name": str(item["name"])[:160], "kind": args.kind} for item in page],
        "next_offset": args.offset + len(page) if args.offset + len(page) < len(selected) else None,
    }


async def execute_tool(name, raw, context, session, *, binding=None):
    try:
        args = ARGUMENTS[name].model_validate(raw)
    except ValidationError:
        raise AppError("VALIDATION_ERROR", "工具参数无效", 422) from None
    if name == "find_resources":
        return find(args, context, session), []
    if name == "search_knowledge":
        if args.library_id is not None:
            active_library(args.library_id, context, session)
        libraries = [args.library_id] if args.library_id else [item["id"] for item in knowledge_libraries(session, context)]
        hits = []
        for start in range(0, len(libraries), 20):
            result = await knowledge.search_knowledge(query=args.query, knowledge_base_ids=libraries[start:start+20],
                                                      context=context, session=session, top_k=5, documents_only=True)
            hits.extend(result["hits"])
        hits.sort(key=lambda hit: Decimal(hit["score"]), reverse=True)
        hits = hits[:5]
        refs = [{"kind": "knowledge", "ref": hit["source_ref"], "href": f"/api/v1/knowledge/versions/{hit['version_id']}"} for hit in hits]
        return {"hits": [{"text": hit["text"][:1000], "source": hit["source_ref"]} for hit in hits]}, refs
    if name == "run_agent":
        if binding is None:
            raise AppError("FORBIDDEN", "需要主智能体的会话授权", 403)
        if not any(item["id"] == args.agent_id and item["version_id"] == args.version_id and item["accepts_text"]
                   for item in authorized_agents(session, context)):
            knowledge.missing()
        run = await scheduler.submit(RunCreate(agent_id=args.agent_id, agent_version_id=args.version_id, prompt=args.prompt),
                                     context, session, harness_binding=binding)
        return {"run_id": run["id"], "status": run["status"]}, [
            {"kind": "agent", "ref": run["id"], "href": f"/?page=runs&run={run['id']}"},
        ]
    version, policy = published_target(args.kind, args.id, args.version_id, context, session)
    fields = [field["name"] for field in version["schema_fields"]]
    if name == "inspect_table":
        allowed, masks = _column_policy(policy, fields)
        return {"version_id": version["id"], "fields": [
            {"name": field["name"], "type": field["type"]}
            for field in version["schema_fields"] if field["name"] in allowed and field["name"] not in masks
        ]}, []
    if args.kind == "table":
        query = args.query.model_copy(update={"limit": min(args.query.limit, 20)})
        result = await database.query_table(table_id=args.id, version_id=version["id"], context=context, session=session,
                                            query=query.model_dump())
        href = f"/api/v1/database/tables/{args.id}/dictionary?version_id={result['version_id']}"
    else:
        filter_rows(decision=policy, rows=[], fields=fields, query=args.query.model_dump())
        normalized = database.normalize_query(args.query.model_dump(), version["schema_fields"])
        query = normalized.model_dump() | {"limit": min(normalized.limit, 20)}
        decimal_fields = {field["name"] for field in version["schema_fields"] if field["type"] == "decimal"}
        rows = [{key: Decimal(value) if key in decimal_fields and value is not None else value for key, value in row["values"].items()}
                for row in version["rows"]]
        result = filter_rows(decision=policy, rows=rows, fields=fields, query=query)
        result.update(version_id=version["id"], source_refs=[f"dataset:{args.id}:version:{version['id']}:sha256:{version['source_sha256']}"])
        href = f"/api/v1/knowledge/versions/{version['id']}"
    refs = [{"kind": "table", "ref": ref, "href": href} for ref in result["source_refs"]]
    return database.wire({key: result[key] for key in ("version_id", "rows", "total", "source_refs")}), refs


def read_agent_run(session, context, run_id):
    authorization = session.get(RunAuthorization, run_id, populate_existing=True)
    if authorization is None or (authorization.user_id, authorization.session_id) != (context.operator_id, context.session_id):
        knowledge.missing()
    run = get_resource(session, "run", run_id, context)
    request = run["request"]
    agent = request.get("agent_id") or request.get("draft_agent_id")
    workflow = request.get("workflow_id") or (request.get("workflow") or {}).get("id")
    if not agent and not workflow:
        knowledge.missing()
    if agent:
        require_execute(session, context, "agent", agent)
    if workflow:
        require_execute(session, context, "workflow", workflow)
    return project_run(session, context, run)


async def agent_result(value, binding):
    run_id = value["run_id"]
    deadline = asyncio.get_running_loop().time() + 135
    while True:
        with SessionLocal() as session:
            context = binding.resolve(session)
            run = read_agent_run(session, context, run_id)
            status = run["status"]
            if status == "succeeded":
                output = json.dumps(run.get("outputs", {}), ensure_ascii=False)
                return {**value, "status": status, "output_excerpt": output[:6000]}
            if status not in {"queued", "running", "resuming"} or asyncio.get_running_loop().time() >= deadline:
                return {**value, "status": status}
        await asyncio.sleep(.5)

