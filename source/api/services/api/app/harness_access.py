"""Server-owned identity binding shared by Harness turns and their delegated runs."""
from contextvars import ContextVar
from dataclasses import dataclass
import hashlib
import hmac
import json

from app.contracts import BusinessContext
from app.errors import AppError


delegated_scope = ContextVar("harness_delegated_scope", default=None)


def scope_changed():
    return AppError("HARNESS_SCOPE_CHANGED", "登录会话、授权范围或资料已变化，本轮结果已停止交付。请重新提问。", 409)


def scope_digest(user, context, session, *, saved_revision=None):
    from app.data_access import policy_version, roles_for_user

    scope = (
        context.principal_type, context.tenant_id, context.workspace_id, context.actor_id,
        context.operator_id, context.session_id, context.role, context.role_id,
        user.company_id, user.department_id, bool(user.must_change_password),
        sorted(roles_for_user(session, user)), sorted(context.permissions),
        sorted(json.loads(user.allowed_entities)),
        policy_version(session, context) if saved_revision is None else saved_revision,
    )
    return hashlib.sha256(json.dumps(scope, separators=(",", ":")).encode()).hexdigest()


def enforce_delegated_scope(user, context, session):
    expected = delegated_scope.get()
    if expected is not None and not hmac.compare_digest(expected, scope_digest(user, context, session)):
        raise scope_changed()


def stored_run_digest(session, run_id, tenant_id, workspace_id):
    from sqlalchemy import select
    from app.db import Resource

    stored = session.scalar(select(Resource.payload).where(
        Resource.kind == "harness_run_binding", Resource.resource_id == run_id,
        Resource.tenant_id == tenant_id, Resource.workspace_id == workspace_id,
    ))
    return json.loads(stored)["digest"] if stored is not None else None


def protect_run_read(session, user, context, run_id):
    expected = stored_run_digest(session, run_id, context.tenant_id, context.workspace_id)
    if expected is not None and (context.principal_type != "human" or
                                 not hmac.compare_digest(expected, scope_digest(user, context, session))):
        raise AppError("NOT_FOUND", "运行结果不可访问", 404)


@dataclass(frozen=True)
class TurnBinding:
    template: str
    digest: str

    @classmethod
    def bind(cls, context, session):
        from app.rbac import RUN_PERMISSIONS, require_any_permission

        if context.principal_type != "human" or not context.session_id or context.operator_id != context.actor_id:
            raise AppError("AUTH_REQUIRED", "需要当前用户的登录会话", 401)
        user = require_any_permission(context, session, RUN_PERMISSIONS)
        return cls(context.model_dump_json(), scope_digest(user, context, session))

    def resolve(self, session):
        from app.rbac import RUN_PERMISSIONS, require_any_permission

        context = BusinessContext.model_validate_json(self.template)
        try:
            user = require_any_permission(context, session, RUN_PERMISSIONS)
        except AppError as error:
            if error.status_code in (401, 403, 404):
                raise scope_changed() from error
            raise
        if not hmac.compare_digest(self.digest, scope_digest(user, context, session)):
            raise scope_changed()
        return context

