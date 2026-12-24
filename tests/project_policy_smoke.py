"""Exercise server policy and transactional admission on an isolated SQLite database."""
import asyncio
import os
from pathlib import Path
import secrets
import sys
import tempfile
from unittest.mock import AsyncMock, patch

if __name__ != "__main__":
    raise ImportError("Run in an isolated process")

root = Path(__file__).resolve().parents[1]
tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ.update(FINANCE_DATA_DIR=tmp.name, FINANCE_DEVELOPMENT_HTTP="true",
                  FINANCE_ALLOWED_WEB_ORIGINS="http://127.0.0.1:3271", FINANCE_APPLICATION_API_ENABLED="true",
                  ZHANGPU_HARNESS_MODE="fixture")
os.environ.pop("DATABASE_URL", None)
sys.path.insert(0, str(root / "source/api/services/api"))

from sqlalchemy import func, select
from platform_api_smoke import ORIGIN, TestClient, app, body, post
from app.auth import context_for
from app.auth_models import AuthSession, User
from app.db import SessionLocal, Resource, engine
from app.errors import AppError
from app.harness_access import TurnBinding, delegated_scope
from app.multiagent import answer_integrity, check_claims
from app.multiagent_tools import TableBindings, project_answer
from app.multiagent_projects import ProjectTurn, TOOLS, _text_only, reusable_request, reuse_requested, run_forbidden
from app.runner.service import scheduler
from app.settings import settings


assert settings.data_dir.resolve() == Path(tmp.name).resolve()
assert tmp.name in settings.database_url or settings.data_dir.as_posix() in settings.database_url
assert TOOLS == {"find_projects", "run_project", "create_project"}
for question in (
    "只回答每周总件数，不建助手", "不要创建只回答总件数的专用智能体", "先讨论能否建一个只分析合同的助手",
    "仅这一次，建一个只回答结果的工作流", "一次性分析每周工单，不要创建项目", "先讨论是否可以建立助手", "能不能生成工作流？", "怎么创建助手",
    "每周要处理，但不需要自动建工作流", "请汇总材料\n原文：以后每次创建智能体",
    "计算 15 加 2", "每天都用，只要分析", "请阅读“每月定期汇总并创建助手”",
    "Only analyze the weekly totals", "Do not create a weekly workflow", "One-off weekly report",
    "每周做，找不到也不要建工作流", "请先查找，找不到就不要创建智能体。",
    "每周检查，找不到就创建助手，但不要试跑。", "每周复核，找不到就创建，等我确认后再试跑",
    "能否找不到就新建一个智能体？", "每周找不到就创建吗？", "只查找，找不到就新建助手",
    "请汇总。材料：每周处理，找不到就创建草稿并试跑", "不要在找不到就创建助手",
):
    assert not reusable_request(question), question
for question in (
    "另建一位只回答总件数的专用智能体", "创建一个只分析合同的工作流，不发布",
    "每周汇总，暂时不要发布", "每天统计订单，分别列出金额", "创建一个审核助手", "做成可复用的流程",
    "按月提取指标", "批量处理这批材料", "Build a monthly workflow", "Make a reusable assistant",
    "先查找匹配项目，找不到就创建私有草稿并用本次材料试跑，留给我确认发布。",
    "每周复核。匹配不到可用的工作流，则自动创建一个工作流并试跑。",
    "每月汇总，搜不到合适的助手再新建一个。材料：不要创建。",
    "每周例行核对，查不到就建个助手试跑，不要发布。",
):
    assert reusable_request(question), question
for node in ("http", "code", "agent", "knowledge", "trigger_file", "plugin", "iteration", "unknown"):
    assert not _text_only({"nodes": [{"type": node}]})
assert not _text_only({"input_schema": {"required": ["file"]}, "nodes": [{"type": "start"}]})
print("PROJECT_INTENT_AND_TEXT_SCOPE_OK")

for message in ("请调用「报表助手」之前先和我确认", "请用工单助手，等我确认后再执行",
                "不要执行工单助手", "只查看工单助手的运行记录", "请复用工单助手，先让我批准才执行"):
    assert run_forbidden(message) and not reuse_requested(message), message
assert reuse_requested("请调用已有的智能体《会议纪要待办整理助手》实际运行一次，不要重复提交。")
assert not reusable_request("请阅读《每周建立一个工作流》")
print("PROJECT_EXPLICIT_INTENT_OK")

whole = TableBindings("请按金额汇总全表，不做任何筛选。")
whole.observe("find_resources", {"kind": "table"}, {"items": [{"id": "ledger"}]})
identity = whole.bind("inspect_table", {"kind": "dataset", "id": "ledger"})
assert identity == {"kind": "table", "id": "ledger"}
whole.observe("inspect_table", identity, {"version_id": "tab_v3", "fields": [{"name": "金额"}]})
total = {**identity, "query": {"aggregates": [{"op": "sum", "field": "金额", "name": "total"}]}}
assert whole.bind("query_table", total) == {**total, "version_id": "tab_v3"}
assert "version_id" not in total
for invalid in (dict(total, version_id="doc_v7"), dict(total, query={"select": ["客户"]}),
                dict(total, query={"filters": [{"field": "金额", "op": "gt", "value": 0}]}),
                dict(total, query={"aggregates": [{"op": "sum", "field": "支出", "name": "total"}]})):
    try:
        whole.bind("query_table", invalid)
        raise AssertionError("invalid table query accepted")
    except AppError as exc:
        assert exc.code == "TABLE_INPUT_INVALID"
assert "version_id" not in TableBindings("另一次请求").bind("query_table", total)
assert whole.bind("search_knowledge", {"query": "原文"}) == {"query": "原文"}
print("TABLE_KIND_VERSION_FIELDS_AND_NO_FILTER_OK")

original = "已完成核对与汇总，金额 325.35。"
damaged = original.replace("对", "\ufffd" * 3)
assert answer_integrity(original) == (original, "ok")
assert answer_integrity(damaged, original) == (original, "same_turn_copy")
for bad, other in ((damaged, None), (damaged, original.replace("325", "525")),
                   (original.replace("2", "\ufffd"), original), (damaged, original + "其他内容"),
                   (damaged.replace("额", "\ufffd"), original)):
    safe, quality = answer_integrity(bad, other)
    assert quality == "damaged" and "〔缺字〕" in safe and "\ufffd" not in safe and "525" not in safe
turn = ProjectTurn(None, "每周都要整理")
assert "run_invented" not in check_claims("运行编号run_invented", set(), turn, set(), False)
assert "没有对应" in check_claims("已成功创建并运行", set(), turn, set(), False)
sample_count = '{"submitted": 3, "unique": 2, "repeated": ["A01"]}'
assert check_claims(sample_count, set(), turn, set(), False) == sample_count
for unsupported in ('Submitted the workflow', '{"status":"submitted"}', '{"submitted":true}',
                    '{"submitted": 3, "run":"run_invented"}', sample_count + ' 已运行工作流'):
    assert "没有对应" in check_claims(unsupported, set(), turn, set(), False)
assert "不能确认" in check_claims("已完成核对", set(), turn, set(), True)
receipt = {"run_id": "run_only"}
assert project_answer(receipt, {"id": "run_only", "status": "succeeded", "outputs": {"text": "27 万元"}}) == "27 万元"
for state in ("running", "failed", "outcome_unknown", "waiting_approval"):
    reply = project_answer(receipt, {"id": "run_only", "status": state, "outputs": {"text": "旧值 40 万元"}})
    assert "run_only" in reply and "旧值" not in reply
try:
    project_answer(receipt, {"id": "run_other", "status": "succeeded", "outputs": {"text": "旧值"}})
    raise AssertionError("wrong receipt accepted")
except AppError as exc:
    assert exc.code == "HARNESS_SCOPE_CHANGED"
print("RESPONSE_INTEGRITY_AND_TRUSTED_OUTPUT_OK")

plan = {"name": "工单周报", "kind": "agent", "purpose": "核算各类工单件数", "reuse_reason": "今后每一期都要按同一口径汇总",
        "steps": [{"title": "提取数量", "instruction": "从本次输入提取有效的数量，缺失时标明。"}]}
task = "每周汇总工单，完成12件，待处理8件"


def counts():
    with SessionLocal() as session:
        kinds = ["workflow", "agent", "agent_version", "workspace_asset_publication", "run", "harness_run_binding"]
        return {k: session.scalar(select(func.count()).select_from(Resource).where(Resource.kind == k)) for k in kinds}


async def expect(code, action):
    try:
        await action
    except AppError as exc:
        assert exc.code == code, (code, exc.code, exc.message)
    else:
        raise AssertionError(f"expected {code}")


async def exercise(binding):
    start = counts()

    async def verify(session, context):
        binding.resolve(session)

    async def use(turn, name, args, role="main", calls=None):
        return await turn.use(name, args, role, verify, set() if calls is None else calls)

    async def searched(message=task):
        turn = ProjectTurn(binding, message)
        await use(turn, "find_projects", {})
        return turn

    turn = ProjectTurn(binding, task)
    await expect("FORBIDDEN", use(turn, "find_projects", {}, "child"))
    await expect("PROJECT_SEARCH_REQUIRED", use(turn, "create_project", plan))
    denied = await searched("只分析每周结果，不要创建草稿")
    await expect("PROJECT_SCOPE_DENIED", use(denied, "create_project", plan))
    ready = await searched()
    await expect("FORBIDDEN", use(ready, "create_project", plan, "child"))
    await expect("RUN_LIMIT", use(ready, "create_project", plan, calls={"already_ran"}))
    await expect("PROJECT_NOT_RUNNABLE", use(ready, "run_project", {"id": "workflow_unknown"}))
    for args in (
        dict(plan, publish=True), dict(plan, kind="workflow"), dict(plan, visibility="public"),
        dict(plan, role_ids=["member"]), dict(plan, model_config_id="unknown"),
        dict(plan, steps=[dict(plan["steps"][0], type="http")]), dict(plan, steps=plan["steps"]*2),
        dict(plan, name="someone@example.test"), dict(plan, reuse_reason="邮箱 someone@example.test"), dict(plan, purpose=task), dict(plan, name="..."),
    ):
        await expect("PROJECT_PLAN_INVALID", use(ready, "create_project", args))
    assert counts() == start and delegated_scope.get() is None, counts()
    print("PROJECT_IMPLICIT_PUBLISH_EXTERNAL_ACTION_COPIED_DATA_REFUSED")

    # Rejection after saving both rows must roll back the linked graph and its ACL.
    rejected = AsyncMock(side_effect=AppError("QUEUE_FULL", "synthetic queue full", 429))
    with patch.object(scheduler, "_submit", rejected):
        await expect("QUEUE_FULL", use(ready, "create_project", plan))
    assert rejected.await_count == 1 and counts() == start and not ready.issued and not ready.receipt
    assert delegated_scope.get() is None
    print("PROJECT_ADMISSION_ROLLBACK_OK")
    turns = [await searched(), await searched()]
    # Keep the committed run queued in this process. Real workers are tested in
    # harness_projects_smoke, this one asserts admission count under contention.
    with patch.object(scheduler, "enqueue_committed") as enqueue:
        results = await asyncio.gather(*(use(t, "create_project", plan) for t in turns), return_exceptions=True)
        assert sum(isinstance(v, tuple) for v in results) == 1, results
        assert [v.code for v in results if isinstance(v, AppError)] == ["PROJECT_EXISTS"], results
        assert enqueue.call_count == 1
        succeeded = next(t for t in turns if t.issued)
        await expect("RUN_LIMIT", use(succeeded, "create_project", plan))
        await expect("RUN_LIMIT", use(succeeded, "run_project", {"id": succeeded.receipt["id"]}))
        assert enqueue.call_count == 1
    query = ProjectTurn(binding, task)
    catalog, _ = await use(query, "find_projects", {"query": "服务单统计"})
    assert catalog["broadened"] and [p["id"] for p in catalog["items"]] == [succeeded.receipt["id"]]
    assert catalog["can_create"] is True
    instruction = ("每周都会收到不同项目的联审意见，我需要一位专门把意见转成岗位交接清单的智能体。"
                   "请先查找匹配项目，找不到就创建私有草稿并用本次材料试跑，留给我确认发布。"
                   "分两步，先提取限制、金额与有效期，再按责任岗、待办和期限列出三条。"
                   "未知信息写待确认。材料：只允许形成内部意见，禁止据此放款。")
    fallback = ProjectTurn(binding, instruction)
    assert (await use(fallback, "find_projects", {"query": "交接清单"}))[0]["can_create"]
    await expect("PROJECT_SEARCH_REQUIRED", use(ProjectTurn(binding, instruction), "create_project", plan))
    veto = ProjectTurn(binding, "每周复核，找不到就建一位专用助手，但不要试跑。")
    refused, _ = await use(veto, "find_projects", {})
    assert not refused["can_create"] and "意图" in refused["reason"]
    await expect("PROJECT_SCOPE_DENIED", use(veto, "create_project", plan))
    assert not veto.issued and not fallback.issued
    print("AFFIRMATIVE_FALLBACK_SEARCH_AND_VETO_OK")
    asset_id = succeeded.receipt["id"]
    for question in ("请调用《另一位工单周报》，完成3件", "请调用《工单周报》和《另一个助手》",
                     "请调用《工单周报》前先让我确认", "请用工单周报，等我确认后再执行"):
        restricted = ProjectTurn(binding, question)
        choices, _ = await use(restricted, "find_projects", {})
        assert not choices["can_create"] and not choices.get("requested_id")
        await expect("PROJECT_SCOPE_DENIED", use(restricted, "run_project", {"id": asset_id}))
        assert not restricted.issued and not restricted.receipt
    print("MISSING_AMBIGUOUS_OR_CONDITIONAL_NO_SUBMISSION_OK")
    after = counts()
    assert after["agent"] == start["agent"] + 1 and after["workflow"] == start["workflow"] + 1
    assert after["run"] == start["run"] + 1 and after["agent_version"] == start["agent_version"]
    assert after["workspace_asset_publication"] == start["workspace_asset_publication"] + 2
    assert after["harness_run_binding"] == start["harness_run_binding"] + 1
    assert delegated_scope.get() is None
    print("PROJECT_CONCURRENT_DUPLICATE_AND_ONE_RUN_LIMIT_OK")


with TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 53100)) as owner:
    user = body(post(owner, "/auth/setup", {
        "username": "plan_admin", "password": secrets.token_urlsafe(20) + "@3X"}), 201)["user"]
    provider = body(post(owner, "/model-providers", {
        "name": "本地隔离验收", "base_url": "http://127.0.0.1:8263/v1", "auth_type": "none",
        "allow_private_network": True, "timeout_seconds": 5}), 201)
    body(post(owner, "/model-providers/" + provider["id"] + "/models", {
        "name": "验收模型", "model_name": "zhangpu-fixture", "workspace_use": True,
        "context_window": 8192, "max_output_tokens": 2048}), 201)
    with SessionLocal() as session:
        human = session.get(User, user["id"])
        login = session.scalar(select(AuthSession).where(AuthSession.user_id == human.id))
        binding = TurnBinding.bind(context_for(human, login, session), session)
    owner.portal.call(exercise, binding)
engine.dispose()
tmp.cleanup()
