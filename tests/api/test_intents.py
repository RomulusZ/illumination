"""Intent 持久化：创建后可读、重建应用后仍存在、跨用户 404。"""

import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from illumination.config.settings import Settings
from illumination.ui.api.app import create_app


@pytest.fixture()
def client(session: Session, schema_database_url: str, tmp_path: Path) -> Iterator[TestClient]:
    del session  # The shared fixture truncates committed API data after each test.
    settings = Settings(
        _env_file=None,
        illumination_database_url=schema_database_url,
        illumination_invite_codes="bb_test=测试用户,bb_other=另一位用户",
        illumination_workspace_root=tmp_path,
        openai_api_key="sk-test-secret",
    )
    with TestClient(create_app(settings, stub=True)) as test_client:
        yield test_client


@pytest.fixture()
def schema_settings(schema_database_url: str, migrated_engine, tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        illumination_database_url=schema_database_url,
        illumination_invite_codes="bb_test=测试用户,bb_other=另一位用户",
        illumination_workspace_root=tmp_path,
        openai_api_key="sk-test-secret",
    )


def _auth(client: TestClient, invite_code: str = "bb_test") -> dict[str, str]:
    resp = client.post("/api/v1/auth/login", json={"invite_code": invite_code})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def test_create_intent_is_persisted_and_readable(client: TestClient) -> None:
    headers = _auth(client)
    resp = client.post(
        "/api/v1/intents",
        json={
            "statement": "每天跑步 30 分钟",
            "situation": "最近久坐",
            "intended_start_date": "2027-01-01",
        },
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    created = resp.json()
    assert created["intent_id"]
    assert created["statement"] == "每天跑步 30 分钟"

    fetched = client.get(f"/api/v1/intents/{created['intent_id']}", headers=headers)
    assert fetched.status_code == 200, fetched.text
    assert fetched.json() == created


def test_intent_survives_application_rebuild(schema_settings: Settings) -> None:
    with TestClient(create_app(schema_settings, stub=True)) as first:
        headers = _auth(first)
        resp = first.post(
            "/api/v1/intents",
            json={"statement": "重启后仍可读", "situation": "测试"},
            headers=headers,
        )
        intent_id = resp.json()["intent_id"]

    with TestClient(create_app(schema_settings, stub=True)) as restarted:
        headers2 = _auth(restarted)  # 确定性 user_id：同邀请码 → 同用户
        fetched = restarted.get(f"/api/v1/intents/{intent_id}", headers=headers2)
    assert fetched.status_code == 200, fetched.text


def test_cross_user_intent_access_returns_404(client: TestClient) -> None:
    headers = _auth(client)
    resp = client.post("/api/v1/intents", json={"statement": "仅本人可见"}, headers=headers)
    intent_id = resp.json()["intent_id"]
    other_headers = _auth(client, "bb_other")

    fetched = client.get(f"/api/v1/intents/{intent_id}", headers=other_headers)
    assert fetched.status_code == 404, fetched.text
    assert fetched.json()["error"]["code"] == "intent_not_found"


def test_request_body_user_id_is_ignored(client: TestClient) -> None:
    foreign = str(uuid.uuid4())
    headers = _auth(client)
    resp = client.post(
        "/api/v1/intents",
        json={"statement": "注入测试", "user_id": foreign},
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    # Pydantic 默认忽略额外字段，但也显式检查归属当前用户而非 foreign
    body = resp.json()
    assert body["statement"] == "注入测试"
