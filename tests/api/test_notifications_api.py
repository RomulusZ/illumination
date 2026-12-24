"""Notifications API: read-only list, ownership isolation."""

from __future__ import annotations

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


def _auth(client: TestClient, invite_code: str = "bb_test") -> dict[str, str]:
    resp = client.post("/api/v1/auth/login", json={"invite_code": invite_code})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def test_list_notifications_empty_for_new_user(client: TestClient) -> None:
    resp = client.get("/api/v1/notifications", headers=_auth(client))
    assert resp.status_code == 200, resp.text
    assert resp.json() == []


def test_list_notifications_requires_auth(client: TestClient) -> None:
    resp = client.get("/api/v1/notifications")
    assert resp.status_code == 401, resp.text


def test_list_notifications_is_isolated_per_user(client: TestClient) -> None:
    resp_a = client.get("/api/v1/notifications", headers=_auth(client, "bb_test"))
    assert resp_a.status_code == 200, resp_a.text
    resp_b = client.get("/api/v1/notifications", headers=_auth(client, "bb_other"))
    assert resp_b.status_code == 200, resp_b.text
    assert resp_a.json() == []
    assert resp_b.json() == []
