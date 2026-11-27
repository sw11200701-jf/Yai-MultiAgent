"""Exercise bundle order and in-flight uninstall using disposable plugin storage."""
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "source/api/services/api"))
from app.plugins import native_install as native
from app.auth_models import AccessRole, User
from app.data_models import UserRoleMembership


def check_workspace_grants(caller, member):
    engine = create_engine("sqlite://")
    for table in (AccessRole.__table__, User.__table__, UserRoleMembership.__table__):
        table.create(engine)
    with Session(engine) as session:
        for role_id, space in (("original", "test"), ("additional", "test"), ("outside", "other")):
            session.add(AccessRole(id=role_id, tenant_id="org", workspace_id=space, name=role_id, key=role_id,
                                   permissions="[]", base_role="member", created_at="", updated_at=""))
        for uid, space, active in (("m", "test", True), ("other-user", "other", True), ("disabled", "test", False)):
            session.add(User(id=uid, tenant_id="org", workspace_id=space, username=uid, display_name=uid, role="member",
                             role_id="original", created_at="", active=active, password_hash="unused"))
        membership = UserRoleMembership(user_id="m", role_id="additional")
        session.add(membership)
        session.commit()
        with patch.object(native, "require_any_permission", return_value=session.get(User, "m")):
            view = native.get_access(native.SAMPLE, caller, session)
            assert {row["value"] for row in view["members"]} == {"m"}
            assert {row["value"] for row in view["roles"]} == {"original", "additional"}
            native.set_access(native.Access(name=native.SAMPLE, role_ids=["additional"], member_ids=[]), caller, session)
            assert native.enabled_patches(member, session)
            for role_ids, member_ids in ((["outside"], []), ([], ["other-user"]), ([], ["disabled"])):
                try:
                    native.set_access(native.Access(name=native.SAMPLE, role_ids=role_ids, member_ids=member_ids), caller, session)
                except native.AppError as error:
                    assert error.code == "NATIVE_ACCESS_INVALID"
                else:
                    raise AssertionError("invalid grant accepted")
            assert native.get_access(native.SAMPLE, caller, session)["role_ids"] == ["additional"]
            session.delete(membership)
            session.commit()
            assert not native.enabled_patches(member, session)


def main():
    with TemporaryDirectory() as tmp:
        work = Path(tmp)
        source = ROOT / "examples/native-plugins" / native.SAMPLE
        fixture = work / "examples/native-plugins" / native.SAMPLE
        shutil.copytree(source, fixture)
        manifest = json.loads((fixture / "package.json").read_text("utf8"))
        manifest["dsh"]["bundle"]["patch"] = ["./cordis.patch.yml", "./override.yml"]
        (fixture / "package.json").write_text(json.dumps(manifest), encoding="utf8")
        (fixture / "override.yml").write_text("- id: yai-dsh-sample-count\n  disabled: true\n", encoding="utf8")
        caller = SimpleNamespace(tenant_id="org", workspace_id="test", actor_id="a", operator_id="a",
                                 principal_type="human", role="super_admin", session_id="s")
        member = SimpleNamespace(**{**vars(caller), "actor_id": "m", "operator_id": "m", "role": "member"})
        session = Mock()
        package = native.Install(name=native.SAMPLE, version="1.0.0")
        switch = native.Toggle(name=native.SAMPLE, enabled=True)
        with patch.object(native, "ROOT", work), patch.object(native.settings, "data_dir", work / "data"), \
                patch.object(native, "require_page"), patch.object(native, "require_any_permission"), patch.object(native, "audit"):
            assert native.install(package, caller, session)["items"][0]["enabled"] is False
            native.set_enabled(switch, caller, session)
            check_workspace_grants(caller, member)
            with native.pinned_patches(caller, session) as first:
                paths = [Path(p) for p in first]
                assert len(paths) == 2 and "insert:" in paths[0].read_text("utf8")
                assert "disabled: true" in paths[1].read_text("utf8")
                with native.pinned_patches(caller, session) as second:
                    assert second == first
                    native.uninstall(native.Package(name=native.SAMPLE), caller, session)
                    assert all(p.is_file() for p in paths)
                    assert native.enabled_patches(caller, session) == []
                    native.install(package, caller, session)
                    native.set_enabled(switch, caller, session)
                    assert native.enabled_patches(caller, session) != first
                assert all(p.is_file() for p in paths)
            assert not any(p.exists() for p in paths)
    print("PASS ordered bundle patches and concurrent uninstall/reinstall leases")


if __name__ == "__main__":
    main()
