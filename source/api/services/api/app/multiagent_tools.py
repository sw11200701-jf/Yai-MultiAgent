"""Discover and use resources as the current caller through the product policies."""
import asyncio
import json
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


def authorized_agents(session, context):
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
        "items": page if args.kind == "agent" else [{"id": item["id"], "name": str(item["name"])[:160]} for item in page],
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
    require_execute(session, context, "agent", run["request"]["agent_id"])
    return project_run(session, context, run)


async def agent_result(value, binding):
    run_id = value["run_id"]
    deadline = asyncio.get_running_loop().time() + 35
    while True:
        with SessionLocal() as session:
            context = binding.resolve(session)
            run = read_agent_run(session, context, run_id)
            status = run["status"]
            if status == "succeeded":
                output = json.dumps(run.get("outputs", {}), ensure_ascii=False)
                return {"run_id": run_id, "status": status, "output_excerpt": output[:6000]}
            if status not in {"queued", "running", "resuming"} or asyncio.get_running_loop().time() >= deadline:
                return {"run_id": run_id, "status": status}
        await asyncio.sleep(.25)

