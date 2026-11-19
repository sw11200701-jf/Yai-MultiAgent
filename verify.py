"""Drive the packaged upgrade through HTTP using generated synthetic data."""
from getpass import getpass
from io import BytesIO
import argparse
import json
import os
from pathlib import Path
import secrets
import sys
from time import monotonic, sleep

import httpx
from docx import Document
from openpyxl import Workbook, load_workbook

ROOT = Path(__file__).resolve().parent
WEB = "http://127.0.0.1:3262"
API = "http://127.0.0.1:8262"


class Client(httpx.Client):
    def __init__(self, base=WEB):
        super().__init__(base_url=base, trust_env=False, timeout=105)
        self.token = None

    def call(self, method, path, expected=200, **kwargs):
        headers = {"Origin": WEB}
        if self.token:
            headers["X-CSRF-Token"] = self.token
        response = self.request(method, "/api/v1" + path, headers=headers, **kwargs)
        assert response.status_code == expected, (method, path, response.status_code, response.text[:400])
        return response

    def sign_in(self, operation, username, password):
        self.token = self.call("GET", "/auth/csrf").json()["csrf_token"]
        response = self.call("POST", "/auth/" + operation, 201 if operation == "setup" else 200,
                             json={"username": username, "password": password})
        assert "zhangpu_multiagent_session" in response.cookies
        result = response.json()
        self.token = result["csrf_token"]
        self.user_id = result["user"]["id"]

    def run_task(self, task, on_event=None):
        with self.stream("POST", "/api/v1/multiagent/tasks", json=task,
                         headers={"X-CSRF-Token": self.token, "Origin": WEB, "Accept-Encoding": "identity"}) as response:
            assert response.status_code == 200, (response.status_code, response.read())
            assert "ndjson" in response.headers["Content-Type"]
            events = []
            for line in response.iter_lines():
                event = json.loads(line)
                events.append(event)
                if on_event:
                    on_event(event)
            return events


def saved(document):
    buffer = BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def seed(client):
    library = client.call("POST", "/knowledge-bases", 201, json={"name": "多智能体演示 " + secrets.token_hex(3)}).json()
    base = "/knowledge-bases/" + library["id"]
    doc = Document()
    doc.add_heading("报销核对演示", level=1)
    doc.add_paragraph("报销需要附发票和审批记录。样例预算上限为 500 元。")
    original = saved(doc)
    upload = client.call("POST", base + "/documents", 201, files={"file": ("报销制度.docx", original)}).json()
    path = "/knowledge/documents/" + upload["id"]
    version = client.call("POST", path + "/rechunk", json={}).json()["id"]
    client.call("POST", path + "/publish", json={"version_id": version})
    download = client.call("GET", "/knowledge/files/" + upload["file_id"] + "/download")
    assert download.content == original
    workbook = client.call("GET", path + "/chunks/latest.xlsx", params={"expected_version_id": version})
    assert workbook.headers["X-Knowledge-Selection"] == "latest-saved"
    with BytesIO(workbook.content) as output:
        exported = load_workbook(output, read_only=True, data_only=True)
        assert any("报销需要附发票" in str(row) for row in exported.active.values)
        exported.close()
    client.call("GET", path + "/chunks/latest.xlsx", 409, params={"expected_version_id": "stale"})
    dataset = client.call("POST", base + "/datasets", 201, json={
        "name": "合成报销台账", "schema_fields": [
            {"name": "金额", "type": "decimal", "required": True},
            {"name": "公司", "type": "string", "required": True},
        ],
    }).json()
    wb = Workbook()
    wb.active.append(["金额", "公司"])
    wb.active.append([125.25, "company-a"])
    wb.active.append([200.10, "company-b"])
    table = saved(wb)
    batch = client.call("POST", "/knowledge/datasets/" + dataset["id"] + "/batches", 201,
                        files={"file": ("报销台账.xlsx", table)}).json()
    dataset["test_version"] = client.call("POST", "/knowledge/batches/" + batch["id"] + "/publish").json()
    return library, dataset, [("示例.docx", original), ("示例.xlsx", table)]


def verify_workspace_slicing(owner, base):
    agent = "/builtin-agents/builtin_document_chunker"
    provider_ids = []
    for suffix, timeout in (("default", 10), ("plan", 20), ("audit", 30)):
        provider = owner.call("POST", "/model-providers", 201, json={
            "name": f"切片验收 {suffix}", "base_url": "http://127.0.0.1:8263/v1",
            "auth_type": "none", "allow_private_network": True, "timeout_seconds": timeout,
        }).json()
        provider_ids.append(provider["id"])
    models = {}
    for suffix, provider_id in zip(("default", "plan", "audit"), provider_ids):
        models[suffix] = owner.call("POST", f"/model-providers/{provider_id}/models", 201, json={
            "name": f"切片验收 {suffix}", "model_name": f"fixture-slicing-{suffix}", "workspace_use": True,
            "context_window": 120000, "max_output_tokens": 8000, "capabilities": {"json_schema": True},
        }).json()
    workspace = owner.call("GET", agent).json()
    workspace = owner.call("PUT", agent + "/settings", json={
        "expected_revision": workspace["config"]["revision"], "expected_config_token": workspace["config_token"],
        "model_config_id": models["default"]["id"],
    }).json()

    def upload(name):
        kb = owner.call("POST", "/knowledge-bases", 201, json={"name": name}).json()["id"]
        document = owner.call("POST", f"/knowledge-bases/{kb}/documents", 201,
                              params={"profile": "portable-slicing-1.0.0"},
                              files={"file": ("审批规则.txt", "审批必须保存经办人与审批记录。".encode())}).json()["id"]
        return kb, document

    def patch(view, **changes):
        return {"expected_revision": view["config"]["revision"], "expected_config_token": view["config_token"], **changes}

    def run(document, expected):
        options = owner.call("GET", "/builtin-agents/builtin_knowledge_chunker/document-job-options",
                             params={"document_id": document}).json()
        assert options["id"] == "builtin_document_chunker" and options["execution_ready"], options
        body = {"document_id": document, "expected_revision": options["revision"],
                "expected_config_token": options["config_token"], "max_model_calls": 8}
        preview_path = agent + "/document-job-budget"
        owner.call("POST", preview_path, 409, json={**body, "expected_config_token": "0" * 64})
        preview = owner.call("POST", preview_path, json=body).json()
        assert preview["mode"] == "preview_only" and 0 < preview["minimum_model_calls"] <= 8
        owner.call("POST", "/builtin-agents/builtin_table_chunker/document-jobs", 422, json=body)
        submitted = owner.call("POST", agent + "/document-jobs", 202, json=body).json()
        assert submitted["reservation"] == preview["reservation"]
        path = "/runs/" + submitted["run_id"]
        # Each model stage commits independently. Keep the fixture deadline
        # finite but allow all eight stages on a loaded development machine.
        deadline = monotonic() + 150
        while monotonic() < deadline:
            result = owner.call("GET", path).json()
            if result["status"] in {"succeeded", "failed", "cancelled", "outcome_unknown"}:
                assert result["status"] == expected, result.get("error") or result
                return result
            sleep(.3)
        raise AssertionError(f"Timed out waiting for {submitted['run_id']}")

    _, doc_a = upload("切片验收知识库甲")
    kb_b, doc_b = upload("切片验收知识库乙")

    def complete(document):
        result = run(document, "succeeded")
        assert result["outputs"]["requires_publish"] is True
        version = result["outputs"]["document_version_id"]
        path = f"/knowledge/documents/{document}/chunks/latest.xlsx"
        exported = owner.call("GET", path, params={"expected_version_id": version})
        assert exported.headers["X-Knowledge-Selection"] == "latest-saved"
        workbook = load_workbook(BytesIO(exported.content), read_only=True, data_only=True)
        assert any("审批必须保存经办人与审批记录" in str(row) for row in workbook.active.values)
        workbook.close()
        return version

    complete(doc_a)
    prompts = workspace["config"]["stage_prompts"] or workspace["portable_recipe"]["stage_prompts"]
    for stage in ("plan", "audit"):
        prompts[stage]["system_prompt"] += "\nVERIFY_WORKSPACE_SLICING"
    overrides = {stage: {"model_config_id": models[stage]["id"], "model_config_version": models[stage]["config_version"]}
                 for stage in ("plan", "audit")}
    options = {**workspace["workflow"]["effective_recipe_options"], "max_context_rounds": 0, "max_repair_rounds": 0}
    body = patch(workspace, stage_prompts=prompts, stage_models=overrides, recipe_options=options)
    owner.call("PUT", agent + "/settings", 422, params={"knowledge_base_id": kb_b}, json=body)
    owner.call("PUT", agent + "/settings", 422, json={**body, "stage_models": {"unknown": overrides["plan"]}})
    preview = owner.call("POST", agent + "/workflow-preview", json=body).json()
    assert preview["effective_recipe_options"]["max_repair_rounds"] == 0
    assert "VERIFY_WORKSPACE_SLICING" in preview["stages"][0]["effective_system_prompt"]
    configured = owner.call("PUT", agent + "/settings", json=body).json()
    owner.call("PUT", agent + "/settings", 409, json=body)
    assert configured["configuration_scope"] == "current_workspace" and configured["config"]["stage_models"] == overrides

    role = owner.call("POST", "/roles", 201, json={"name": "合成切片写入探针", "base_role": "admin",
        "permissions": ["page.ai", "chunker.config.manage"]}).json()
    with Client(base) as delegated:
        test_account(delegated, "verify_slicing_admin", secrets.token_urlsafe(20),
                     tenant="demo-enterprise", workspace="demo-workspace", role="admin", role_id=role["id"])
        assert delegated.call("GET", agent).json()["config"]["revision"] == configured["config"]["revision"]
        denied = delegated.call("PUT", agent + "/settings", 403, json=patch(configured, recipe_options=options)).json()
        assert denied["error"]["code"] == "FORBIDDEN", denied

    with Client(base) as other:
        test_account(other, "verify_slicing_other", secrets.token_urlsafe(20),
                     tenant="demo-enterprise", workspace="verify-slicing-other-space")
        separate = other.call("GET", agent).json()
        assert separate["config"]["model_config_id"] is None and separate["config"]["stage_models"] is None
        other.call("PUT", agent + "/settings", 409, json={
            **patch(separate, recipe_options=options), "expected_config_token": configured["config_token"],
        })
        other.call("PUT", agent + "/settings", json=patch(separate, recipe_options={**options, "max_repair_rounds": 1}))
        assert owner.call("GET", agent).json()["config"] == configured["config"]

    draft = complete(doc_a)
    complete(doc_b)
    prompts["audit"]["system_prompt"] += "\nVERIFY_BLOCKING_AUDIT"
    configured = owner.call("PUT", agent + "/settings", json=patch(configured, stage_prompts=prompts)).json()
    stopped = run(doc_a, "failed")
    events = owner.call("GET", f"/runs/{stopped['id']}/events").json()["items"]
    assert "SLICING_PENDING_REVIEW" in json.dumps(events), events
    path = f"/knowledge/documents/{doc_a}/chunks/latest.xlsx"
    owner.call("GET", path, params={"expected_version_id": draft})
    owner.call("PUT", agent + "/settings", json=patch(configured, source_scope=[kb_b]))
    readiness = owner.call("GET", agent + "/document-job-options", params={"document_id": doc_a}).json()
    assert not readiness["execution_ready"] and readiness["reason_code"] == "SLICING_SCOPE_DENIED"
    owner.call("POST", agent + "/document-jobs", 422, json={
        "document_id": doc_a, "expected_revision": readiness["revision"], "expected_config_token": readiness["config_token"],
    })
    print("Workspace admin and isolation, model routes, denied sources, stop branch and XLSX verified", flush=True)


def test_account(client, username, password, *, tenant="verification-tenant", workspace="verification-workspace",
                 role="super_admin", company=None, role_id=None):
    from app.auth import password_hash
    from app.auth_models import User
    from app.db import SessionLocal, new_id, utc_now
    from app.rbac import seed_roles
    identifier = new_id("user")
    with SessionLocal.begin() as session:
        seed_roles(session, tenant, workspace)
        session.add(User(id=identifier, username=username, display_name=username,
                         password_hash=password_hash(password), tenant_id=tenant,
                         workspace_id=workspace, role=role, role_id=role_id, company_id=company, active=True,
                         created_at=utc_now(), allowed_entities="[]"))
    client.sign_in("login", username, password)
    return identifier


def verify_resource_boundaries(base, owner):
    def publish_library(name, text):
        library = owner.call("POST", "/knowledge-bases", 201, json={"name": name}).json()
        doc = Document()
        doc.add_paragraph(text)
        item = owner.call("POST", f"/knowledge-bases/{library['id']}/documents", 201,
                          files={"file": ("验收.docx", saved(doc))}).json()
        version = owner.call("POST", f"/knowledge/documents/{item['id']}/rechunk", json={}).json()
        owner.call("POST", f"/knowledge/documents/{item['id']}/publish", json={"version_id": version["id"]})
        return library["id"], item, version["id"]

    def publish_table(parent, name, data):
        table = owner.call("POST", f"/databases/{parent}/tables", 201, json={
            "name": name, "schema_fields": [{"name": "公司", "type": "string"}, {"name": "金额", "type": "decimal"}],
        }).json()
        return table["id"], table_version(table["id"], data)

    def table_version(table, data):
        batch = owner.call("POST", f"/database/tables/{table}/imports", 201,
                           files={"file": ("验收.csv", data.encode("utf-8-sig"))}).json()
        return owner.call("POST", f"/database/batches/{batch['id']}/publish").json()

    def probe(client, name, **args):
        event = client.run_task({"message": "FIXTURE_SCOPE " + json.dumps({"name": name, "args": args}, ensure_ascii=False)})[-1]
        assert event["event"] == "answer", event
        return event

    def rejected(event):
        assert "无法完成" in event["text"] and not event["sources"], event

    shared, doc, shared_version = publish_library("范围验收共享库", "范围验收 共享文档 can_read_scope")
    private, _, _ = publish_library("范围验收私有库", "范围验收 私有文档 private_scope_token")
    database = owner.call("POST", "/databases", 201, json={"name": "范围验收数据库"}).json()["id"]
    table, old = publish_table(database, "范围验收授权表", "公司,金额\ncompany-a,10\ncompany-b,900\n")
    current = table_version(table, "公司,金额\ncompany-a,12\ncompany-b,999\n")
    blocked_table, blocked_version = publish_table(database, "范围验收来源受限表", "公司,金额\ncompany-a,555\n")
    with Client(base) as restricted:
        member = test_account(restricted, "verify_scope", secrets.token_urlsafe(20),
                              tenant="demo-enterprise", workspace="demo-workspace", role="member", company="company-a")

        def grant(kind, identifier, **rules):
            owner.call("PUT", f"/data-access/{kind}/{identifier}", json={"grants": [
                {"subject_type": "user", "subject_id": member, "preset": "use", **rules},
            ]})

        for kind, identifier in (("knowledge_base", shared), ("knowledge_document", doc["id"]),
                                 ("knowledge_version", shared_version), ("document", doc["file_id"]), ("database", database)):
            grant(kind, identifier)
        grant("data_table", table, row_scope={"template": "companies", "field": "公司", "ids": ["company-a"]},
              columns={"hide": ["公司"]})
        grant("data_file", blocked_version["file_id"], effect="deny")
        library_list = json.loads(probe(restricted, "find_resources", kind="knowledge", query="范围验收")["text"])
        assert {item["id"] for item in library_list["items"]} == {shared}, library_list
        hits = probe(restricted, "search_knowledge", query="范围验收")
        assert "can_read_scope" in hits["text"] and "private_scope_token" not in hits["text"], hits
        rejected(probe(restricted, "search_knowledge", query="范围验收", library_id=private))
        tables = json.loads(probe(restricted, "find_resources", kind="table", query="范围验收")["text"])
        assert {item["id"] for item in tables["items"]} == {table}, tables
        query = {"aggregates": [{"op": "sum", "field": "金额", "name": "total_amount"}]}
        schema = json.loads(probe(restricted, "inspect_table", kind="table", id=table)["text"])
        assert schema == {"version_id": current["id"], "fields": [{"name": "金额", "type": "decimal"}]}, schema
        scoped = probe(restricted, "query_table", kind="table", id=table, version_id=current["id"], query_json=json.dumps(query))
        assert json.loads(scoped["text"])["rows"] == [{"total_amount": "12"}], scoped
        hidden_filter = {**query, "filters": [{"field": "公司", "op": "eq", "value": "company-b"}]}
        rejected(probe(restricted, "query_table", kind="table", id=table, query_json=json.dumps(hidden_filter)))
        rejected(probe(restricted, "inspect_table", kind="table", id=blocked_table))
        rejected(probe(owner, "query_table", kind="table", id=table, version_id=old["id"], query_json=json.dumps(query)))
        rejected(probe(owner, "query_table", kind="table", id=table, version_id=blocked_version["id"], query_json=json.dumps(query)))
    print("Same-workspace private libraries, source-file denial, company rows, hidden filters and mismatched versions checked", flush=True)


def verify(base, data, only_api, check_ordinary=False):
    assert data.is_relative_to(ROOT / "runtime"), "Use an isolated verification database"
    os.environ["FINANCE_DATA_DIR"] = str(data)
    os.environ["DATABASE_URL"] = ""
    sys.path.insert(0, str(ROOT / "source/api/services/api"))
    print("HTTP setup", flush=True)
    with Client(base) as owner, Client(base) as outsider, Client(base) as anonymous:
        owner_password = secrets.token_urlsafe(20)
        owner.sign_in("setup", "verify_owner", owner_password)
        owner.call("GET", "/multiagent/status")
        anonymous.call("GET", "/multiagent/status", 401)
        wrong_cookie = anonymous.cookies
        wrong_cookie.set("zhangpu_session", owner.cookies.get("zhangpu_multiagent_session"))
        anonymous.call("GET", "/multiagent/status", 401)
        library, dataset, modern = seed(owner)
        template = ROOT / "source/api/services/api/app/reporting/assets/document-base-v1.pptx"
        for filename, contents in [*modern, ("示例.pptx", template.read_bytes())]:
            admitted = owner.call("POST", "/knowledge-bases/" + library["id"] + "/documents", 201,
                                  params={"profile": "portable-slicing-1.0.0"},
                                  files={"file": (filename, contents)}).json()
            original = owner.call("GET", "/knowledge/files/" + admitted["file_id"] + "/download")
            assert original.content == contents
        specialists = owner.call("GET", "/builtin-agents").json()["items"]
        assert len(specialists) == 3 and all(item["workflow"] for item in specialists)
        print("Knowledge, exact originals, latest XLSX export and three specialist workflows", flush=True)
        verify_workspace_slicing(owner, base)
        assert owner.call("GET", "/multiagent/agents").json() == {"items": []}
        greeting = owner.run_task({"message": "你好"})
        assert greeting[-1]["event"] == "answer" and not any(event["event"] == "tool" for event in greeting), greeting
        task = {"message": "核对报销规则，并汇总合成报销台账的金额"}
        missing_csrf = owner.post("/api/v1/multiagent/tasks", json=task)
        assert missing_csrf.status_code == 403
        owner.call("POST", "/multiagent/tasks", 422, json={
            **task, "company_id": "foreign", "session_id": "forged", "permissions": ["resources.execute"],
        })
        events = owner.run_task(task)
        assert events[-1]["event"] == "answer", events
        assert "325.35" in events[-1]["text"] and "报销需要附发票" in events[-1]["text"], events[-1]
        assert {source["kind"] for source in events[-1]["sources"]} == {"knowledge", "table"}
        tools = [event["tool"] for event in events if event["event"] == "tool"]
        assert tools == ["delegate_review", "search_knowledge", "find_resources", "inspect_table", "query_table"], events
        starts = [event["child_id"] for event in events if event["event"] == "child_start"]
        completed = [event["child_id"] for event in events if event["event"] == "child_done"]
        assert len(starts) == 1 and starts == completed
        print("Harness native child " + starts[0] + " and verified total 325.35", flush=True)
        workflow = owner.call("POST", "/workflows", 201, json={
            "name": "验收流程", "schemaVersion": "2.0",
            "nodes": [{"id": "start", "type": "start"},
                      {"id": "answer", "type": "answer", "inputs": {"result": {"text": "验收智能体结果"}}}],
            "edges": [{"source": "start", "target": "answer"}],
        }).json()
        agent = owner.call("POST", "/agents", 201, json={
            "name": "验收智能体", "agent_type": "advanced", "main_workflow_id": workflow["id"],
        }).json()
        owner.call("POST", f"/agents/{agent['id']}/publish", 201)
        selected = owner.call("GET", "/multiagent/agents").json()["items"]
        assert len(selected) == 1 and selected[0]["id"] == agent["id"]
        selected_run = owner.call("POST", "/runs", 202, json={
            "agent_id": agent["id"], "agent_version_id": selected[0]["version_id"],
            "message": {"type": "text", "text": "请回答"},
        }).json()
        assert selected_run["id"]
        invoked = owner.run_task({"message": "调用智能体：验收智能体"})
        assert "验收智能体结果" in invoked[-1].get("text", ""), invoked
        delegated_run = next(source["ref"] for source in invoked[-1]["sources"] if source["kind"] == "agent")
        from sqlalchemy import select
        from app.auth import context_for, digest
        from app.auth_models import AuthSession, RunAuthorization, User
        from app.db import OwnershipAudit, Resource, SessionLocal
        from app.errors import AppError
        from app.execution.storage import fresh_context
        from app.harness_access import delegated_scope
        from app.imports.documents import validate_extraction_request
        from app.multiagent_tools import read_agent_run
        from app.plugins.service import resolve_binding
        with Client(base) as second_login:
            second_login.sign_in("login", "verify_owner", owner_password)
            second_login.call("GET", f"/runs/{delegated_run}", 404)
            with SessionLocal() as session:
                owner_login = session.scalar(select(AuthSession).where(
                    AuthSession.token_hash == digest(owner.cookies.get("zhangpu_multiagent_session"))))
                other_login = session.scalar(select(AuthSession).where(
                    AuthSession.token_hash == digest(second_login.cookies.get("zhangpu_multiagent_session"))))
                assert session.get(RunAuthorization, delegated_run).session_id == owner_login.id != other_login.id
                context = context_for(session.get(User, owner.user_id), other_login, session)
                try:
                    read_agent_run(session, context, delegated_run)
                except AppError as error:
                    assert error.status_code == 404
                else:
                    raise AssertionError("A different login must not read a delegated result")
                stored = session.scalar(select(Resource.payload).where(
                    Resource.kind == "harness_run_binding", Resource.resource_id == delegated_run))
                delegated_digest = json.loads(stored)["digest"]
                token = delegated_scope.set(delegated_digest)
                try:
                    delegated_context = fresh_context(session, delegated_run)
                    assert delegated_context.session_id == owner_login.id
                    try:
                        resolve_binding(None, delegated_context, session)
                    except AppError as error:
                        assert error.code == "HARNESS_SOURCE_UNGOVERNED"
                    else:
                        raise AssertionError("An unmanaged connector must not be resolved during delegation")
                    try:
                        validate_extraction_request(file_id="document_scope_probe", context=delegated_context, session=session)
                    except AppError as error:
                        assert error.code == "HARNESS_SOURCE_UNGOVERNED"
                    else:
                        raise AssertionError("Delegation must use governed retrieval for document content")
                finally:
                    delegated_scope.reset(token)
                last_seen = owner_login.last_seen_at
            owner.call("GET", "/multiagent/status")
            with SessionLocal() as session:
                assert session.get(AuthSession, owner_login.id).last_seen_at == last_seen
        print("Authorized published agent available to select and invoked by the main agent", flush=True)
        test_account(outsider, "verify_other", secrets.token_urlsafe(20))
        assert outsider.call("GET", "/multiagent/agents").json() == {"items": []}
        for kind, resource in (("knowledge", library), ("dataset", dataset)):
            rejected = outsider.run_task({"message": f"FIXTURE_FOREIGN {kind} {resource['id']}"})
            assert not rejected[-1]["sources"] and "无法完成" in rejected[-1]["text"], rejected
        with Client(base) as limited:
            member = test_account(limited, "verify_company", secrets.token_urlsafe(20),
                                  tenant="demo-enterprise", workspace="demo-workspace", role="member", company="company-a")
            version = dataset["test_version"]
            for kind, identifier in (("knowledge_base", library["id"]), ("knowledge_dataset", dataset["id"]),
                                     ("knowledge_version", version["id"]), ("knowledge_file", version["file_id"])):
                grant = {"subject_type": "user", "subject_id": member, "preset": "use"}
                if kind == "knowledge_dataset":
                    grant["row_scope"] = {"template": "companies", "field": "公司", "ids": ["company-a"]}
                    grant["columns"] = {"hide": ["公司"]}
                owner.call("PUT", f"/data-access/{kind}/{identifier}", json={"grants": [grant]})
            limited_result = limited.run_task({"message": "汇总我有权访问的台账金额"})
            assert "125.25" in limited_result[-1].get("text", "") and "325.35" not in limited_result[-1]["text"], limited_result
            assert limited.call("GET", "/multiagent/agents").json() == {"items": []}
            owner.call("PUT", f"/data-access/knowledge_dataset/{dataset['id']}", json={"grants": [{
                "subject_type": "user", "subject_id": member, "preset": "use", "columns": {"hide": ["公司"]},
            }]})
            search = limited.run_task({"message": "检索词：company-a"})
            assert search[-1]["event"] == "answer" and not search[-1]["sources"], search
            assert "company-a" not in search[-1]["text"]
            assert not limited.call("GET", f"/knowledge/versions/{version['id']}/chunks").json()["items"]
        print("Company-scoped member received only the permitted amount 125.25", flush=True)
        failed = owner.run_task({**task, "message": "FIXTURE_FAIL"})
        assert failed[-1]["event"] == "error" and not any(item["event"] == "answer" for item in failed)
        repeat = owner.run_task({**task, "message": "沿用前文检索词再核对", "recent_questions": [task["message"]]})
        assert repeat[-1]["event"] == "answer" and starts[0] not in [e.get("child_id") for e in repeat]
        assert not list((ROOT / "runtime/harness-tasks").glob("turn-*"))
        with SessionLocal() as session:
            actions = list(session.scalars(select(OwnershipAudit.action).where(OwnershipAudit.resource_kind == "harness_task")))
        assert actions.count("harness.completed") == 8 and actions.count("harness.tool") == 14
        assert actions.count("harness.failed") == 1 and actions.count("harness.tool_denied") == 2
        print("Cross-workspace, session/cookie, CSRF, model failure and audit checks passed", flush=True)
        verify_resource_boundaries(base, owner)

        def block_final(change):
            seen = False

            def after_evidence(event):
                nonlocal seen
                if event["event"] == "child_done":
                    seen = True
                    change()

            held = owner.run_task({"message": task["message"] + "\nFIXTURE_HOLD_FINAL"}, on_event=after_evidence)
            assert seen and held[-1].get("code") == "HARNESS_SCOPE_CHANGED", held
            assert not any(event["event"] == "answer" for event in held), held
            return held[0]["run_id"]

        def change_company():
            # Isolate the identity-fingerprint check from policy revision bumps.
            with SessionLocal.begin() as session:
                session.get(User, owner.user_id).company_id = "changed-company"

        company_block = block_final(change_company)
        with SessionLocal() as session:
            token = delegated_scope.set(delegated_digest)
            try:
                try:
                    fresh_context(session, delegated_run)
                except AppError as error:
                    assert error.code == "HARNESS_SCOPE_CHANGED"
                else:
                    raise AssertionError("A delegated worker must reject changed authority")
            finally:
                delegated_scope.reset(token)
        source_block = block_final(lambda: owner.call("POST", f"/knowledge/datasets/{dataset['id']}/disable"))
        session_block = block_final(lambda: owner.call("POST", "/auth/logout"))
        with SessionLocal() as session:
            stopped = set(session.scalars(select(OwnershipAudit.resource_id).where(OwnershipAudit.action == "harness.scope_changed")))
        assert {company_block, source_block, session_block} <= stopped
        print("Company change, source withdrawal and session logout blocked in-flight answers", flush=True)
        if not only_api:
            assert owner.get("/?page=workbench").status_code == 200
        if check_ordinary:
            assert httpx.get("http://127.0.0.1:3261/", trust_env=False, timeout=8).status_code == 200
            assert httpx.get("http://127.0.0.1:8260/healthz", trust_env=False, timeout=8).status_code == 200
            print("Original and upgrade Web/API responded in parallel", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed-demo", action="store_true")
    parser.add_argument("--check-ordinary", action="store_true")
    args = parser.parse_args()
    if args.seed_demo:
        with Client() as owner:
            owner.sign_in("login", input("升级版账号：").strip(), getpass("升级版密码："))
            library, _, _ = seed(owner)
            print("已创建独立演示知识库与数据集 " + library["name"])
    else:
        marker = json.loads((ROOT / "runtime/launcher.json").read_text("utf-8"))
        if not marker["verification"] or marker["mode"] != "fixture":
            raise SystemExit("Start with .\\start.ps1 -Verification before running verification.")
        verify(WEB, Path(marker["data_dir"]).resolve(), False, args.check_ordinary)

