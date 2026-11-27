"""Per-turn extension authority and single-use, same-login approvals."""
import asyncio
import secrets

from fastapi import APIRouter, Depends, Request
from pydantic import ValidationError

from app.auth import identity
from app.connections.security import redact
from app.db import SessionLocal, get_session
from app.errors import AppError
from app.harness_access import TurnBinding, scope_changed
from app.rbac import audit
from . import harness_extensions as ext

MODELS = {"list_extensions": ext.Search, "load_skill": ext.Load, "call_plugin": ext.Call}
# The Harness uses one API worker. Restart or turn cancellation expires all pending approvals.
pending = {}
router = APIRouter()


class Decision(ext.Strict):
    approved: bool


@router.post("/multiagent/confirmations/{identifier}")
async def confirm(identifier: str, body: Decision, request: Request, session=Depends(get_session)):
    caller = identity(request)
    binding = TurnBinding.bind(caller, session)
    item = pending.get(identifier)
    if item is None or binding.digest != item[0] or item[1].done():
        raise AppError("CONFIRMATION_EXPIRED", "此确认已结束或不属于当前登录", 409)
    item[1].set_result(body.approved)
    return {"approved": body.approved}


class ExtensionTurn:
    def __init__(self, binding, run_id):
        self.binding = binding
        self.run_id = run_id
        self.notifications = asyncio.Queue()
        self.receipts = {}
        self.searches = []
        self.issued = set()

    def verify(self, session, context):
        try:
            for (identifier, child), previous in self.receipts.items():
                if ext.receipt(*ext.active(identifier, context, session, child)) != previous:
                    raise scope_changed()
            for args, child, previous in self.searches:
                if ext.digest(ext.find(args, context, session, child)) != previous:
                    raise scope_changed()
        except AppError as error:
            raise scope_changed() from error

    async def authorize(self, name, arguments):
        identifier = secrets.token_hex(20)
        future = asyncio.get_running_loop().create_future()
        pending[identifier] = (self.binding.digest, future)
        try:
            self.notifications.put_nowait({"event": "approval", "id": identifier, "name": name,
                                          "arguments": redact(arguments)})
            try:
                approved = await asyncio.wait_for(future, 45)
            except TimeoutError:
                approved = False
            if not approved:
                raise AppError("APPROVAL_DECLINED", "本次调用未获确认", 409)
        finally:
            pending.pop(identifier, None)
            self.notifications.put_nowait({"event": "approval_closed", "id": identifier})

    def log(self, session, context, call_id, status, ext_id, name, kind, child, code=None):
        audit(session, context, "harness.extension_" + status, "harness_task", self.run_id, {
            "tenant": context.tenant_id, "workspace": context.workspace_id, "call_id": call_id,
            "extension_id": ext_id, "name": name, "kind": kind, "child": child, "code": code})

    async def use(self, name, raw, child, verify):
        try:
            args = MODELS[name].model_validate(raw)
        except ValidationError:
            raise AppError("VALIDATION_ERROR", "扩展参数格式无效", 422) from None
        call_id = secrets.token_hex(12)
        failure = {"name": "扩展", "kind": "", "status": "denied"}
        try:
            return await self.execute(name, args, child, verify, call_id, failure)
        except AppError as error:
            if name != "list_extensions":
                with SessionLocal.begin() as session:
                    context = self.binding.resolve(session)
                    self.log(session, context, call_id, failure["status"], args.id, failure["name"],
                             failure["kind"], child, error.code)
            raise

    async def execute(self, name, args, child, verify, call_id, failure):
        with SessionLocal() as session:
            context = self.binding.resolve(session)
            await verify(session, context)
            if name == "list_extensions":
                value = ext.find(args, context, session, child)
                self.searches.append((args, child, ext.digest(value)))
                return value, []
            pref, info, resource = ext.active(args.id, context, session, child)
            stamp = ext.receipt(pref, info, resource)
            kind = pref["target"]["kind"]
            failure.update(name=info["name"], kind=kind)
            if (name == "load_skill") != (kind == "skill"):
                raise ext.unavailable()
            if name == "load_skill":
                data = ext.guidance(args, pref, resource)
        if name == "call_plugin":
            if info["write"]:
                method = "MCP" if kind == "mcp" else resource["endpoint"]["method"]
                await self.authorize(f"{info['name']} · {info['connection']} ({method})", args.arguments)
            with SessionLocal() as session:
                context = self.binding.resolve(session)
                await verify(session, context)
                pref, info, resource = ext.active(args.id, context, session, child)
                if ext.receipt(pref, info, resource) != stamp:
                    raise scope_changed()
                if info["write"]:
                    fingerprint = ext.digest([args.id, args.arguments])
                    if fingerprint in self.issued:
                        raise AppError("ALREADY_ISSUED", "本轮已发出相同调用，请核对执行记录", 409)
                    self.issued.add(fingerprint)
                self.log(session, context, call_id, "issued", args.id, info["name"], kind, child)
                session.commit()
                failure["status"] = "unconfirmed" if info["write"] else "failed"
                try:
                    data = await ext.invoke(pref, info, resource, args.arguments, context, session)
                except AppError as error:
                    if error.code in {"VALIDATION_ERROR", "INVALID_BINDING", "CONNECTION_BLOCKED", "EXECUTE_DENIED"}:
                        failure["status"] = "denied"
                    elif info["write"]:
                        raise AppError("OUTCOME_UNKNOWN", "服务调用结果待核实，请在调用记录中查看，勿重复提交", 502) from error
                    raise
                if kind == "mcp" and data.get("isError") is True:
                    failure["status"] = "failed"
                    raise AppError("TOOL_ERROR", "MCP 工具返回执行失败，请核对调用记录", 502)
        ref = f"{kind}:{args.id}:{call_id}"
        with SessionLocal.begin() as session:
            context = self.binding.resolve(session)
            if ext.receipt(*ext.active(args.id, context, session, child)) != stamp:
                raise scope_changed()
            self.receipts[args.id, child] = stamp
            self.log(session, context, call_id, "completed", args.id, info["name"], kind, child)
        return (data if kind == "skill" else {"name": info["name"], "data": data, "source": ref}), [
            {"kind": kind, "ref": ref, "name": info["name"],
             "href": f"/?page=extensions&tab=history&run={self.run_id}"}]
