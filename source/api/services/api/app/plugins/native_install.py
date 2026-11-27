"""Download pinned DSH bundles and manage workspace installations and run leases."""
from contextlib import ExitStack, closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import tempfile
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app.auth_models import AccessRole, User
from app.context import get_context
from app.data_access import roles_for_user
from app.db import get_session
from app.errors import AppError
from app.rbac import RUN_PERMISSIONS, audit, require_any_permission
from app.settings import settings
from .native_catalog import SAMPLE, market_items
from .permissions import require_page

ROOT = Path(__file__).resolve().parents[6]
BRIDGE = ROOT / "harness"
REGISTRY = "https://registry.npmjs.org"
NAME = re.compile(r"(?:@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*")
VERSION = re.compile(r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?")
router = APIRouter()


class Package(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(max_length=214, min_length=1)


class Install(Package):
    version: str = Field(max_length=128, min_length=1)


class Toggle(Package):
    enabled: bool


ScopeID = Annotated[str, Field(min_length=1, max_length=100)]


class Access(Package):
    role_ids: list[ScopeID] = Field(max_length=10000)
    member_ids: list[ScopeID] = Field(max_length=10000)


def permitted(ctx):
    return bool(ctx.principal_type == "human" and ctx.session_id and ctx.role == "super_admin"
                and ctx.actor_id == ctx.operator_id)


def require_manager(ctx, session):
    require_page(ctx, session, "page.plugins")
    if not permitted(ctx):
        raise AppError("FORBIDDEN", "只有超级管理员可以管理原生插件", 403)


def scope_dir(ctx):
    key = json.dumps([ctx.tenant_id, ctx.workspace_id], ensure_ascii=False).encode()
    return settings.data_dir / "native-plugins" / hashlib.sha256(key).hexdigest()[:24]


@contextmanager
def state(base, *, write=False):
    base.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(base / "state.db", timeout=5)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("CREATE TABLE IF NOT EXISTS installs (name TEXT PRIMARY KEY, version TEXT NOT NULL, enabled INTEGER NOT NULL, folder TEXT NOT NULL, patch TEXT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS retired (folder TEXT PRIMARY KEY)")
        db.execute("""CREATE TABLE IF NOT EXISTS plugin_access (
            name TEXT NOT NULL REFERENCES installs(name) ON DELETE CASCADE,
            kind TEXT NOT NULL, subject TEXT NOT NULL, PRIMARY KEY(name,kind,subject))""")
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield db


@contextmanager
def package_lock(base, name):
    # A crash releases the OS file lock with the database connection.
    locks = base / "locks"
    locks.mkdir(parents=True, exist_ok=True)
    identity = hashlib.sha256(name.encode()).hexdigest()[:24]
    with closing(sqlite3.connect(locks / (identity + ".db"), timeout=0.15)) as lock:
        try:
            lock.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            raise AppError("NATIVE_BUSY", "正在处理这个插件，请稍后刷新", 409) from exc
        yield


def discard(base, folder):
    target = (base / folder).resolve()
    if target.parent != base.resolve() or not re.fullmatch(r"p-[a-f0-9]{24}", target.name):
        raise ValueError("unexpected native plugin directory")
    if target.exists():
        shutil.rmtree(target)


def collect_retired(base):
    # A read transaction on each bundle stays open for the lifetime of its Harness run.
    with state(base, write=True) as db:
        for row in db.execute("SELECT folder FROM retired").fetchall():
            folder = row["folder"]
            try:
                lease = base / folder / ".lease.db"
                if lease.is_file():
                    with closing(sqlite3.connect(lease, timeout=0)) as check:
                        check.execute("BEGIN EXCLUSIVE")
                discard(base, folder)
            except (sqlite3.OperationalError, OSError):
                continue
            db.execute("DELETE FROM retired WHERE folder=?", (folder,))


def list_items(ctx):
    with state(scope_dir(ctx)) as db:
        rows = db.execute("SELECT name,version,enabled FROM installs ORDER BY name")
        return {"can_manage": permitted(ctx), "items": [
            {"name": row["name"], "version": row["version"], "enabled": bool(row["enabled"])} for row in rows]}


def checked(name, version):
    if NAME.fullmatch(name) and VERSION.fullmatch(version):
        for row in market_items():
            if row["name"] == name and version in row["installable_versions"]:
                return row.get("engines", {}).get(version, "")
    raise AppError("NATIVE_NOT_IN_CATALOG", "目录中没有这个可安装版本，请刷新目录", 422)


def node_executable():
    shipped = BRIDGE / "node_modules/node-win-x64/bin/node.exe"
    node = str(shipped) if os.name == "nt" and shipped.is_file() else shutil.which("node")
    if not node:
        raise AppError("NATIVE_RUNTIME_MISSING", "缺少 Node 运行环境，请修复安装包", 503)
    return node


def npm_cli(node):
    candidates = [ROOT / "runtime/npm/bin/npm-cli.js", Path(node).parent / "node_modules/npm/bin/npm-cli.js"]
    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    if npm:
        resolved = Path(npm).resolve()
        candidates.extend([resolved.parent / "node_modules/npm/bin/npm-cli.js", resolved])
    for candidate in candidates:
        if candidate.is_file() and candidate.name == "npm-cli.js":
            return str(candidate)
    raise AppError("NATIVE_RUNTIME_MISSING", "安装环境缺少 npm，请使用完整分发包", 503)


def prepare(base, stage, name, version, market_range):
    node = node_executable()
    env = {k: v for k, v in os.environ.items() if k.upper() in {"SYSTEMROOT", "WINDIR", "TEMP", "TMP",
           "TMPDIR", "PATH", "PATHEXT", "COMSPEC", "LC_ALL", "LANG"}}
    env["PATH"] = str(Path(node).parent) + os.pathsep + env.get("PATH", "")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if name == SAMPLE:
        source = ROOT / "examples/native-plugins" / SAMPLE
        if not source.is_dir():
            raise AppError("NATIVE_RUNTIME_MISSING", "分发包中缺少内置示例", 503)
        shutil.copytree(source, stage / "node_modules" / name)
    else:
        # Do not inherit the service account's npm credentials, user config, or cache.
        with tempfile.TemporaryDirectory(dir=base) as tmp:
            home = Path(tmp)
            for config in ("user.npmrc", "global.npmrc"):
                (home / config).touch()
            env.update(HOME=tmp, USERPROFILE=tmp, NPM_CONFIG_USERCONFIG=str(home / "user.npmrc"),
                       NPM_CONFIG_GLOBALCONFIG=str(home / "global.npmrc"), NPM_CONFIG_CACHE=str(home / "cache"),
                       NPM_CONFIG_GIT=str(home / "git-disabled"))
            (stage / "package.json").write_text('{"private":true}', encoding="utf8")
            command = [node, npm_cli(node), "install", "--ignore-scripts", "--no-audit", "--no-fund",
                       "--no-bin-links", "--legacy-peer-deps", "--omit=dev", "--fetch-retries=1",
                       "--fetch-timeout=20000", "--registry=" + REGISTRY, name + "@" + version]
            try:
                subprocess.run(command, cwd=stage, env=env, timeout=90, check=True, capture_output=True,
                               creationflags=flags)
            except (subprocess.SubprocessError, OSError) as exc:
                raise AppError("NATIVE_DOWNLOAD_FAILED", "下载失败，请检查 npm 网络连接及版本是否仍然可用", 502) from exc
    try:
        result = subprocess.run([node, "--experimental-import-meta-resolve", str(Path(__file__).with_name("native_prepare.mjs")),
                                 str(BRIDGE), str(stage), name, version, market_range], cwd=stage, env=env,
                                timeout=45, check=True, capture_output=True, text=True, encoding="utf8",
                                creationflags=flags)
        patches = [(stage / file).resolve(strict=True) for file in json.loads(result.stdout)]
        if not patches or any(not patch.is_relative_to(stage) or not patch.is_file() for patch in patches):
            raise ValueError("patch location")
    except (subprocess.SubprocessError, OSError, ValueError) as exc:
        raise AppError("NATIVE_INCOMPATIBLE", "插件入口、依赖或版本与当前 Harness 不兼容", 422) from exc
    with closing(sqlite3.connect(stage / ".lease.db")) as lease, lease:
        lease.execute("CREATE TABLE marker (id INTEGER)")
    return json.dumps([p.relative_to(stage).as_posix() for p in patches])


def patch_paths(base, row):
    stored = row["patch"]
    paths = json.loads(stored) if stored.startswith("[") else [stored]
    return [base / row["folder"] / path for path in paths]


@router.get("/native-installed")
def installed(context=Depends(get_context), session=Depends(get_session)):
    require_page(context, session, "page.plugins")
    if permitted(context):
        collect_retired(scope_dir(context))
    return list_items(context)


def access_choices(ctx, session):
    roles = session.execute(select(AccessRole.id, AccessRole.name).where(
        AccessRole.tenant_id == ctx.tenant_id, AccessRole.workspace_id == ctx.workspace_id,
        AccessRole.base_role != "super_admin").order_by(AccessRole.name, AccessRole.id))
    members = session.execute(select(User.id, User.display_name, User.username).where(
        User.tenant_id == ctx.tenant_id, User.workspace_id == ctx.workspace_id,
        User.active.is_(True), User.role != "super_admin").order_by(User.display_name, User.username))
    return {"roles": [{"value": rid, "label": label} for rid, label in roles],
            "members": [{"value": uid, "label": f"{label}（{username}）" if label and label != username else username}
                        for uid, label, username in members]}


def check_installed(db, name):
    if db.execute("SELECT 1 FROM installs WHERE name=?", (name,)).fetchone() is None:
        raise AppError("NATIVE_NOT_INSTALLED", "插件尚未安装", 404)


@router.get("/native-access")
def get_access(name: Annotated[str, Query(min_length=1, max_length=214)],
               context=Depends(get_context), session=Depends(get_session)):
    require_manager(context, session)
    with state(scope_dir(context)) as db:
        check_installed(db, name)
        rows = db.execute("SELECT kind,subject FROM plugin_access WHERE name=?", (name,)).fetchall()
    view = access_choices(context, session)
    for kind, key in (("member", "members"), ("role", "roles")):
        live = {entry["value"] for entry in view[key]}
        view[kind + "_ids"] = sorted(row["subject"] for row in rows if row["kind"] == kind and row["subject"] in live)
    return view


@router.put("/native-access")
def set_access(body: Access, context=Depends(get_context), session=Depends(get_session)):
    require_manager(context, session)
    view = access_choices(context, session)
    subjects = []
    for kind, key, ids in (("member", "members", body.member_ids), ("role", "roles", body.role_ids)):
        allowed = {entry["value"] for entry in view[key]}
        if set(ids) - allowed:
            raise AppError("NATIVE_ACCESS_INVALID", "所选角色或成员在当前空间不可用，请刷新后重新选择", 422)
        view[kind + "_ids"] = sorted(set(ids))
        subjects.extend((body.name, kind, uid) for uid in view[kind + "_ids"])
    base = scope_dir(context)
    with package_lock(base, body.name), state(base, write=True) as db:
        check_installed(db, body.name)
        db.execute("DELETE FROM plugin_access WHERE name=?", (body.name,))
        db.executemany("INSERT INTO plugin_access (name,kind,subject) VALUES (?,?,?)", subjects)
    audit(session, context, "native_plugin.access", "native_plugin", body.name,
          {"role_ids": view["role_ids"], "member_ids": view["member_ids"]})
    session.commit()
    return view


@router.post("/native-install")
def install(body: Install, context=Depends(get_context), session=Depends(get_session)):
    require_manager(context, session)
    name, version = body.name, body.version
    market_range = checked(name, version)
    base = scope_dir(context)
    with package_lock(base, name):
        with state(base) as db:
            row = db.execute("SELECT version FROM installs WHERE name=?", (name,)).fetchone()
        if row:
            if row["version"] == version:
                return list_items(context)
            raise AppError("NATIVE_VERSION_CONFLICT", "请先卸载已安装版本，再安装新版本", 409)
        with tempfile.TemporaryDirectory(dir=base) as tmp:
            stage = Path(tmp) / "bundle"
            stage.mkdir()
            patch = prepare(base, stage, name, version, market_range)
            session.rollback()
            require_manager(context, session)
            folder = "p-" + uuid.uuid4().hex[:24]
            try:
                with state(base, write=True) as db:
                    stage.rename(base / folder)
                    db.execute("INSERT INTO installs VALUES (?,?,0,?,?)", (name, version, folder, patch))
            except BaseException:
                discard(base, folder)
                raise
        audit(session, context, "native_plugin.install", "native_plugin", name, {"version": version})
        session.commit()
    collect_retired(base)
    return list_items(context)


@router.put("/native-enabled")
def set_enabled(body: Toggle, context=Depends(get_context), session=Depends(get_session)):
    require_manager(context, session)
    base = scope_dir(context)
    with package_lock(base, body.name), state(base, write=True) as db:
        row = db.execute("SELECT folder,patch FROM installs WHERE name=?", (body.name,)).fetchone()
        if not row:
            raise AppError("NATIVE_NOT_INSTALLED", "插件尚未安装", 404)
        if body.enabled and not all(p.is_file() for p in patch_paths(base, row)):
            raise AppError("NATIVE_INCOMPATIBLE", "插件文件缺失，请重新安装", 422)
        db.execute("UPDATE installs SET enabled=? WHERE name=?", (int(body.enabled), body.name))
    audit(session, context, "native_plugin.toggle", "native_plugin", body.name, {"enabled": body.enabled})
    session.commit()
    return list_items(context)


@router.post("/native-uninstall")
def uninstall(body: Package, context=Depends(get_context), session=Depends(get_session)):
    require_manager(context, session)
    base = scope_dir(context)
    with package_lock(base, body.name), state(base, write=True) as db:
        db.execute("INSERT OR IGNORE INTO retired SELECT folder FROM installs WHERE name=?", (body.name,))
        db.execute("DELETE FROM installs WHERE name=?", (body.name,))
    collect_retired(base)
    audit(session, context, "native_plugin.uninstall", "native_plugin", body.name)
    session.commit()
    return list_items(context)


@contextmanager
def pinned_patches(context, session):
    if context.principal_type != "human" or not context.session_id or context.actor_id != context.operator_id:
        yield []
        return
    user = require_any_permission(context, session, RUN_PERMISSIONS)
    manager = permitted(context)
    roles = set() if manager else roles_for_user(session, user)
    base = scope_dir(context)
    paths = []
    try:
        with ExitStack() as leases:
            with state(base, write=True) as db:
                rows = db.execute("""
                    SELECT folder, patch FROM installs AS plugin
                    WHERE enabled=1 AND (? OR EXISTS (
                        SELECT 1 FROM plugin_access AS grant_ WHERE grant_.name=plugin.name
                        AND ((kind='member' AND subject=?) OR
                             (kind='role' AND subject IN (SELECT value FROM json_each(?))))
                    )) ORDER BY name""", (manager, context.actor_id, json.dumps(sorted(roles))))
                for row in rows:
                    folder = base / row["folder"]
                    lease = leases.enter_context(closing(sqlite3.connect(folder / ".lease.db")))
                    lease.execute("BEGIN")
                    lease.execute("SELECT * FROM marker").fetchall()
                    bundle_patches = patch_paths(base, row)
                    if not all(p.is_file() for p in bundle_patches):
                        raise AppError("NATIVE_INCOMPATIBLE", "已启用插件文件缺失，请重新安装", 409)
                    paths.extend(str(p) for p in bundle_patches)
            yield paths
    finally:
        if paths:
            collect_retired(base)


def enabled_patches(context, session):
    with pinned_patches(context, session) as paths:
        return paths
