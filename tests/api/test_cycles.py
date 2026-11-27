"""Cycle and Action HTTP flows against isolated PostgreSQL."""

import uuid
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from illumination.config.settings import Settings
from illumination.ui.api.app import create_app
from tests.fakes import FakeClock

NOW = datetime(2026, 11, 16, 4, 0, tzinfo=UTC)
START = NOW + timedelta(days=1)
END = START + timedelta(days=7)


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
    app = create_app(settings, stub=True)
    app.state.runtime = replace(app.state.runtime, clock=FakeClock(NOW))
    with TestClient(app) as test_client:
        yield test_client


def _auth(client: TestClient, invite_code: str = "bb_test") -> dict[str, str]:
    response = client.post("/api/v1/auth/login", json={"invite_code": invite_code})
    assert response.status_code == 200
    client.cookies.clear()
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _lock(client: TestClient, headers: dict[str, str]) -> dict[str, object]:
    response = client.post(
        "/api/v1/goals/lock",
        headers=headers,
        json={
            "goal": {
                "goal_id": str(uuid.uuid4()),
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
            "readiness": {
                "statement": "每周跑步三次，每次 30 分钟",
                "metric_key": "primary",
                "baseline_state": "unknown",
                "target_value": 3,
                "feedback_interval_days": 7,
                "constraints_none": True,
                "q1_validity": "yes",
                "q2_availability": "now",
            },
        },
    )
    assert response.status_code == 201
    return response.json()


def _create_cycle(
    client: TestClient,
    headers: dict[str, str],
    locked: dict[str, object],
    *,
    seq: int = 1,
    start_at: datetime = START,
) -> dict[str, object]:
    goal = locked["goal"]
    version = locked["version"]
    assert isinstance(goal, dict) and isinstance(version, dict)
    response = client.post(
        "/api/v1/cycles",
        headers=headers,
        json={
            "goal_id": goal["goal_id"],
            "goal_version_id": version["version_id"],
            "seq": seq,
            "start_at": start_at.isoformat(),
            "end_at": (start_at + timedelta(days=7)).isoformat(),
            "budget_minutes": 180,
        },
    )
    assert response.status_code == 201
    return response.json()


def _create_action(
    client: TestClient, headers: dict[str, str], cycle_id: str
) -> dict[str, object]:
    response = client.post(
        f"/api/v1/cycles/{cycle_id}/actions",
        headers=headers,
        json={
            "seq": 1,
            "title": "跑步 30 分钟",
            "metric_key": "primary",
            "duration_min": 30,
        },
    )
    assert response.status_code == 201
    return response.json()


def test_cycle_and_action_http_flow_with_idempotent_completion(client: TestClient) -> None:
    headers = _auth(client)
    locked = _lock(client, headers)
    cycle = _create_cycle(client, headers, locked)
    assert cycle["state"] == "frozen"
    assert client.get("/api/v1/cycles/current", headers=headers).status_code == 404

    activated = client.post(f"/api/v1/cycles/{cycle['cycle_id']}/activate", headers=headers)
    assert activated.status_code == 200
    assert activated.json()["state"] == "active"
    current = client.get("/api/v1/cycles/current", headers=headers)
    assert current.status_code == 200
    assert current.json()["cycle_id"] == cycle["cycle_id"]

    action = _create_action(client, headers, str(cycle["cycle_id"]))
    assert action["status"] == "pending"
    first = client.post(
        f"/api/v1/actions/{action['action_id']}/complete", headers=headers, json={}
    )
    assert first.status_code == 200
    assert first.json()["already_completed"] is False
    assert first.json()["action"]["status"] == "done"
    completed_at = first.json()["action"]["completed_at"]

    replay = client.post(
        f"/api/v1/actions/{action['action_id']}/complete", headers=headers, json={}
    )
    assert replay.status_code == 200
    assert replay.json()["already_completed"] is True
    replayed_at = datetime.fromisoformat(replay.json()["action"]["completed_at"])
    assert replayed_at == datetime.fromisoformat(completed_at)


def test_second_active_cycle_returns_domain_error(client: TestClient) -> None:
    headers = _auth(client)
    locked = _lock(client, headers)
    first = _create_cycle(client, headers, locked)
    second = _create_cycle(client, headers, locked, seq=2, start_at=END)
    activated = client.post(f"/api/v1/cycles/{first['cycle_id']}/activate", headers=headers)
    assert activated.status_code == 200

    response = client.post(f"/api/v1/cycles/{second['cycle_id']}/activate", headers=headers)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "cycle_activation_rejected"


def test_activation_more_than_fourteen_days_early_is_rejected(client: TestClient) -> None:
    headers = _auth(client)
    cycle = _create_cycle(
        client, headers, _lock(client, headers), start_at=NOW + timedelta(days=15)
    )

    response = client.post(f"/api/v1/cycles/{cycle['cycle_id']}/activate", headers=headers)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "cycle_activation_rejected"


def test_repeated_activation_is_rejected_as_invalid_transition(client: TestClient) -> None:
    headers = _auth(client)
    cycle = _create_cycle(client, headers, _lock(client, headers))
    path = f"/api/v1/cycles/{cycle['cycle_id']}/activate"
    assert client.post(path, headers=headers).status_code == 200

    response = client.post(path, headers=headers)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "cycle_activation_rejected"


def test_action_on_frozen_cycle_returns_domain_error(client: TestClient) -> None:
    headers = _auth(client)
    cycle = _create_cycle(client, headers, _lock(client, headers))

    response = client.post(
        f"/api/v1/cycles/{cycle['cycle_id']}/actions",
        headers=headers,
        json={"seq": 1, "title": "跑步", "metric_key": "primary", "duration_min": 30},
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "action_rejected"


def test_cross_user_access_and_user_id_request_fields_are_rejected(client: TestClient) -> None:
    owner_headers = _auth(client)
    locked = _lock(client, owner_headers)
    cycle = _create_cycle(client, owner_headers, locked)
    client.post(f"/api/v1/cycles/{cycle['cycle_id']}/activate", headers=owner_headers)
    action = _create_action(client, owner_headers, str(cycle["cycle_id"]))
    other_headers = _auth(client, "bb_other")

    activation = client.post(f"/api/v1/cycles/{cycle['cycle_id']}/activate", headers=other_headers)
    completion = client.post(
        f"/api/v1/actions/{action['action_id']}/complete", headers=other_headers, json={}
    )
    goal = locked["goal"]
    version = locked["version"]
    assert isinstance(goal, dict) and isinstance(version, dict)
    spoofed = client.post(
        "/api/v1/cycles",
        headers=other_headers,
        json={
            "goal_id": goal["goal_id"],
            "goal_version_id": version["version_id"],
            "seq": 1,
            "start_at": START.isoformat(),
            "end_at": END.isoformat(),
            "user_id": str(uuid.uuid4()),
        },
    )

    assert activation.status_code == 404
    assert activation.json()["error"]["code"] == "cycle_not_found"
    assert completion.status_code == 404
    assert completion.json()["error"]["code"] == "action_not_found"
    assert spoofed.status_code == 422
    assert spoofed.json()["error"]["code"] == "invalid_request"
