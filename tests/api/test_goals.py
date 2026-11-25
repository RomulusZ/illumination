"""Intent and Goal HTTP lifecycle tests against isolated PostgreSQL."""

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


def _auth(client: TestClient, invite_code: str = "bb_test") -> dict[str, str]:
    response = client.post("/api/v1/auth/login", json={"invite_code": invite_code})
    assert response.status_code == 200
    client.cookies.clear()
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _readiness() -> dict[str, object]:
    return {
        "statement": "每周跑步三次，每次 30 分钟",
        "metric_key": "primary",
        "baseline_state": "unknown",
        "target_value": 3,
        "feedback_interval_days": 7,
        "constraints_none": True,
        "q1_validity": "yes",
        "q2_availability": "now",
    }


def _lock_payload(goal_id: str | None = None) -> dict[str, object]:
    return {
        "goal": {
            "goal_id": goal_id or str(uuid.uuid4()),
            "name_final": "每周跑步三次",
            "intent": "advance",
            "role": "primary",
            "status": "active",
        },
        "version": {
            "statement": "每周跑步三次，每次 30 分钟",
            "intent": "advance",
            "role": "primary",
            "feedback_interval_days": 7,
            "interval_source": "user_input",
            "deadline_end": "2027-02-16",
            "has_no_constraints": True,
            "change_kind": "initial",
            "effective_at": "2000-01-01T00:00:00Z",
            "metrics": [
                {
                    "metric_key": "primary",
                    "name": "每周跑步次数",
                    "kind": "numeric",
                    "unit_code": "count",
                    "display_unit_code": "count",
                    "baseline_state": "unknown",
                    "target_value": 3,
                    "threshold_source": "user_input",
                    "written_in": "plan",
                }
            ],
        },
        "readiness": _readiness(),
    }


def _lock(client: TestClient, headers: dict[str, str]) -> dict[str, object]:
    response = client.post("/api/v1/goals/lock", json=_lock_payload(), headers=headers)
    assert response.status_code == 201
    return response.json()


def test_intent_readiness_lock_and_read_flow(
    client: TestClient,
) -> None:
    headers = _auth(client)
    intent = client.post(
        "/api/v1/intents",
        json={"statement": "建立规律跑步习惯", "situation": "当前久坐"},
        headers=headers,
    )
    assert intent.status_code == 201
    assert intent.json()["intent_id"]
    assert intent.json()["statement"] == "建立规律跑步习惯"

    readiness = client.post("/api/v1/readiness", json=_readiness(), headers=headers)
    assert readiness.status_code == 200
    assert readiness.json()["level"] == "L3"
    assert readiness.json()["stop_lock"] is False

    locked = _lock(client, headers)
    goal = locked["goal"]
    version = locked["version"]
    assert locked["created"] is True
    assert goal["status"] == "active"
    assert goal["started_at"] is not None
    assert version["effective_at"] != "2000-01-01T00:00:00+00:00"

    current = client.get("/api/v1/goals/current", headers=headers)
    assert current.status_code == 200
    assert current.json()["goal"]["goal_id"] == goal["goal_id"]
    assert current.json()["version"]["version_no"] == 1

    stored_version = client.get(f"/api/v1/goals/{goal['goal_id']}/versions/1", headers=headers)
    assert stored_version.status_code == 200
    assert stored_version.json()["version_id"] == version["version_id"]


def test_lock_replay_returns_existing_version_without_duplicate_write(
    client: TestClient,
) -> None:
    headers = _auth(client)
    payload = _lock_payload()
    first = client.post("/api/v1/goals/lock", json=payload, headers=headers)
    replay = client.post("/api/v1/goals/lock", json=payload, headers=headers)

    assert first.status_code == 201
    assert replay.status_code == 200
    assert replay.json()["created"] is False
    assert replay.json()["version"]["version_id"] == first.json()["version"]["version_id"]


def test_not_ready_lock_returns_409(client: TestClient) -> None:
    headers = _auth(client)
    payload = _lock_payload()
    payload["readiness"] = {
        key: value for key, value in _readiness().items() if key != "feedback_interval_days"
    }

    response = client.post("/api/v1/goals/lock", json=payload, headers=headers)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "goal_not_ready"


def test_invalid_lock_shape_returns_422(client: TestClient) -> None:
    headers = _auth(client)
    payload = _lock_payload()
    goal = payload["goal"]
    assert isinstance(goal, dict)
    payload["goal"] = {**goal, "status": "archived"}

    response = client.post("/api/v1/goals/lock", json=payload, headers=headers)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "goal_lock_rejected"


def test_cross_user_read_replay_and_withdraw_return_404(client: TestClient) -> None:
    owner_headers = _auth(client)
    locked = _lock(client, owner_headers)
    goal_id = locked["goal"]["goal_id"]
    other_headers = _auth(client, "bb_other")

    replay = client.post("/api/v1/goals/lock", json=_lock_payload(goal_id), headers=other_headers)
    version = client.get(f"/api/v1/goals/{goal_id}/versions/1", headers=other_headers)
    withdraw = client.post(f"/api/v1/goals/{goal_id}/withdraw", headers=other_headers)

    for response in (replay, version, withdraw):
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "goal_not_found"
    assert client.get("/api/v1/goals/current", headers=owner_headers).status_code == 200


def test_withdraw_within_24_hours_closes_current_goal(client: TestClient) -> None:
    headers = _auth(client)
    locked = _lock(client, headers)
    goal_id = locked["goal"]["goal_id"]

    response = client.post(f"/api/v1/goals/{goal_id}/withdraw", headers=headers)

    assert response.status_code == 200
    assert response.json()["status"] == "withdrawn"
    assert response.json()["closed_at"] is not None
    assert client.get("/api/v1/goals/current", headers=headers).status_code == 404


def test_goal_routes_are_in_openapi(client: TestClient) -> None:
    schema = client.app.openapi()

    assert "/api/v1/intents" in schema["paths"]
    assert "/api/v1/readiness" in schema["paths"]
    assert "/api/v1/goals/lock" in schema["paths"]
    assert "/api/v1/goals/current" in schema["paths"]
