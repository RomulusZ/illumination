"""持久会话：重启恢复、重新登录身份连续、登出撤销与过期拒绝。"""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from httpx import Response
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session

from illumination.config.settings import Settings
from illumination.repo.sql_session_store import SqlSessionStore
from illumination.types.auth import AuthSession
from illumination.ui.api.app import create_app
from tests.fakes import FakeClock


@pytest.fixture
def settings(schema_database_url: str, migrated_engine: Engine) -> Settings:
    return Settings(
        _env_file=None,
        illumination_database_url=schema_database_url,
        illumination_invite_codes="bb_test=测试用户",
        openai_api_key="sk-test-secret",
    )


def _login(client: TestClient) -> dict[str, str]:
    response = client.post("/api/v1/auth/login", json={"invite_code": "bb_test"})
    assert response.status_code == 200, response.text
    return response.json()


def _me(client: TestClient, token: str) -> Response:
    return client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})


def _client(settings: Settings) -> TestClient:
    return TestClient(create_app(settings, stub=True))


def test_token_survives_application_rebuild(settings: Settings) -> None:
    with _client(settings) as first:
        issued = _login(first)

    # 模拟进程重启：同一数据库上的全新应用、全新 AuthService 与会话存储。
    with _client(settings) as restarted:
        response = _me(restarted, issued["access_token"])

    assert response.status_code == 200, response.text
    assert response.json()["user_id"] == issued["user_id"]
    assert response.json()["display_name"] == "测试用户"


def test_relogin_after_restart_keeps_same_user_id(settings: Settings) -> None:
    with _client(settings) as first:
        before = _login(first)
    with _client(settings) as restarted:
        after = _login(restarted)

    assert after["user_id"] == before["user_id"]


def test_logout_revokes_token(settings: Settings) -> None:
    with _client(settings) as client:
        issued = _login(client)
        headers = {"Authorization": f"Bearer {issued['access_token']}"}

        revoked = client.post("/api/v1/auth/logout", headers=headers)

        assert revoked.status_code == 200, revoked.text
        rejected = _me(client, issued["access_token"])
        assert rejected.status_code == 401
        assert rejected.json()["error"]["code"] == "authentication_required"


def test_expired_token_is_rejected(settings: Settings, schema_database_url: str) -> None:
    engine = create_engine(schema_database_url)
    expired_clock = FakeClock(datetime.now(UTC) - timedelta(days=8))
    with Session(engine) as session:
        SqlSessionStore(session, clock=expired_clock).save(
            "expired-token",
            AuthSession(user_id="user-expired", display_name="过期用户", csrf_token="csrf"),
        )

    with _client(settings) as client:
        response = _me(client, "expired-token")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "authentication_required"
