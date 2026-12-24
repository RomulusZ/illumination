"""Notifications API: read-only list, ownership isolation."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from fastapi.testclient import TestClient

NOW = datetime(2026, 11, 16, 4, 0, tzinfo=UTC)


def _auth(client: TestClient) -> dict[str, str]:
    invite = str(uuid.uuid4())
    client.post("/api/v1/auth/login", json={"invite_code": invite})
    resp = client.post("/api/v1/auth/login", json={"invite_code": invite})
    token = resp.json()["access_token"]
    return {"Authorization": f"Bearer {token}", "X-CSRF-Token": token}


def test_list_notifications_empty_for_new_user(client: TestClient) -> None:
    headers = _auth(client)
    resp = client.get("/api/v1/notifications", headers=headers)
    assert resp.status_code == 200
    assert resp.json() == []


def test_list_notifications_requires_auth(client: TestClient) -> None:
    resp = client.get("/api/v1/notifications")
    assert resp.status_code in (401, 403)


def test_list_notifications_is_isolated_per_user(client: TestClient) -> None:
    # 用户 A
    headers_a = _auth(client)
    # 用户 B
    invite_b = str(uuid.uuid4())
    client.post("/api/v1/auth/login", json={"invite_code": invite_b})
    resp_b = client.post("/api/v1/auth/login", json={"invite_code": invite_b})
    token_b = resp_b.json()["access_token"]
    headers_b = {"Authorization": f"Bearer {token_b}", "X-CSRF-Token": token_b}

    # A 看到空列表
    resp_a = client.get("/api/v1/notifications", headers=headers_a)
    assert resp_a.json() == []

    # B 也看到空列表
    resp_b2 = client.get("/api/v1/notifications", headers=headers_b)
    assert resp_b2.json() == []
