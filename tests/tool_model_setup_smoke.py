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

        assert not choices(admin).get("setup")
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
        print("PASS setup eligibility, consent, stale version, authorization, rollback, deduplication and model preservation")


if __name__ == "__main__":
    with TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
        exercise(temporary)
