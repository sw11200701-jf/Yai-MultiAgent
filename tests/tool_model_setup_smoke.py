"""Exercise the setup screen's real API with a disposable database. No inference."""
from contextlib import closing
import os
from pathlib import Path
import secrets
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch


def exercise(home):
    os.environ.update(FINANCE_DATA_DIR=home, FINANCE_DEVELOPMENT_HTTP="true",
                      FINANCE_ALLOWED_WEB_ORIGINS="http://127.0.0.1:3271",
                      FINANCE_APPLICATION_API_ENABLED="true", ZHANGPU_HARNESS_MODE="catalog")
    os.environ.pop("DATABASE_URL", None)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "source/api/services/api"))
    from model_network_smoke import TestClient, app, ORIGIN, body, post
    from app.errors import AppError
    from app.settings import settings
    assert settings.data_dir.resolve() == Path(home).resolve()
    assert home in settings.database_url or Path(home).as_posix() in settings.database_url
    route = "/multiagent/model"
    with TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 53000)) as admin, closing(
        TestClient(app, base_url=ORIGIN)
    ) as member:
        body(post(admin, "/auth/setup", {"username": "model_admin",
                                        "password": secrets.token_urlsafe(22) + "@9A"}), 201)
        user = body(post(admin, "/users", {"username": "model_user", "role_id": "member"}), 201)
        body(post(member, "/auth/login", {"username": "model_user", "password": user["initial_password"]}), 200)
        body(post(member, "/auth/password", {"current_password": user["initial_password"],
                                            "new_password": secrets.token_urlsafe(22) + "@9A"}), 200)

        def choices(client):
            return body(client.get("/api/v1" + route), 200)

        def state(client, ready=True):
            with patch("app.multiagent.runtime_ready", return_value=ready):
                return body(client.get("/api/v1/multiagent/status"), 200)

        def select(client, key):
            csrf = body(client.get("/api/v1/auth/csrf"), 200)["csrf_token"]
            return body(client.put("/api/v1" + route, json={"model_id": key},
                                    headers={"Origin": ORIGIN, "X-CSRF-Token": csrf}), 200)

        assert not choices(admin).get("setup")
        assert state(admin)["reason"] == "model"
        assert state(admin, False)["reason"] == "runtime"
        provider = body(post(admin, "/model-providers", {
            "name": "Test provider", "base_url": "https://api.deepseek.com/v1",
            "auth_type": "api_key", "api_key": secrets.token_urlsafe(34), "timeout_seconds": 60,
        }), 201)
        path = "/model-providers/" + provider["id"] + "/models"
        for name in ("Review", "Writing"):
            body(post(admin, path, {"name": name, "model_name": "deepseek-flash",
                                    "capabilities": {"tools": False}}), 201)

        def profiles():
            rows = body(admin.get("/api/v1" + path), 200)["items"]
            return {row["id"]: row for row in rows}

        original = profiles()
        candidate, = choices(admin)["setup"]
        assert state(admin)["reason"] == "tools" and not choices(admin)["automatic_model_id"]
        assert set(candidate) == {"id", "name", "platform", "version"} and candidate["id"] in original
        assert not choices(member).get("setup")
        payload = {"source_id": candidate["id"], "version": candidate["version"], "confirm_workspace_use": True}
        setup = route + "/setup"
        assert post(member, setup, payload).status_code == 403
        assert post(admin, setup, dict(payload, confirm_workspace_use=False)).status_code == 422
        assert post(admin, setup, dict(payload, confirm_workspace_use="true")).status_code == 422
        assert post(admin, setup, dict(payload, version="stale")).status_code == 409
        assert post(admin, setup, dict(payload, source_id="other")).status_code == 409
        with patch("app.multiagent.choose_model", side_effect=AppError("CONFLICT", "transaction test", 409)):
            assert post(admin, setup, payload).status_code == 409
        assert profiles() == original and choices(admin)["model_id"] is None
        created = body(post(admin, setup, payload), 200)
        assert created == choices(admin)
        option, = created["options"]
        selected = created["model_id"]
        assert selected and selected == option["id"] and selected not in original
        assert not created.get("setup") and not choices(member)["model_id"]
        assert post(admin, setup, payload).status_code == 409
        after = profiles()
        assert len(after) == 3 and all(after[key] == value for key, value in original.items())
        assert after[selected]["capabilities"]["tools"] and not after[selected]["capabilities"]["reasoning_profile"]
        assert after[selected]["visibility"] == "public" and after[selected]["provider_id"] == provider["id"]
        assert state(admin)["available"]
        assert state(member)["available"] and choices(member)["automatic_model_id"] == selected
        assert not choices(member)["model_id"]  # Automatic mode never rewrites a preference.
        select(admin, None)
        assert state(admin)["available"] and choices(admin)["automatic_model_id"] == selected
        with patch("app.secrets.read_secret", return_value=None):
            assert state(admin)["reason"] == "credential"
        with patch("app.multiagent.selected_model", return_value="deleted"):
            assert state(admin)["reason"] == "selection"
        with patch.dict(os.environ, ZHANGPU_HARNESS_MODE="fixture"):
            assert state(admin)["mode"] == "fixture" and not choices(admin)["automatic_model_id"]
        with patch.dict(os.environ, ZHANGPU_HARNESS_MODE="deepseek", ZHANGPU_HARNESS_DEEPSEEK_KEY=""):
            assert state(admin)["reason"] == "credential"
        body(post(admin, path, {"name": "Second profile", "model_name": "deepseek-flash",
                                "capabilities": {"tools": True}}), 201)
        assert not choices(admin)["automatic_model_id"] and state(admin)["reason"] == "choose"
        assert post(admin, "/multiagent/tasks", {"message": "test"}).status_code in (409, 503)
        select(admin, selected)
        assert state(admin)["available"] and state(member)["reason"] == "choose"
        print("PASS single authorized model, priority, ambiguity, missing secret, unavailable runtime, no cross-account selection")
        print("PASS setup eligibility, consent, stale version, authorization, rollback, deduplication and model preservation")


if __name__ == "__main__":
    with TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
        exercise(temporary)
