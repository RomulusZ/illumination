"""Cycle review closure and goal terminal-state HTTP flows."""

import uuid
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from illumination.config.settings import Settings
from illumination.ui.api.app import create_app
from tests.fakes import FakeClock

NOW = datetime(2026, 11, 16, 4, 0, tzinfo=UTC)
CYCLE_START = NOW - timedelta(days=8)
CYCLE_END = NOW - timedelta(days=1)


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


def _lock(client: TestClient, headers: dict[str, str]) -> dict[str, Any]:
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
    return dict(response.json())


def _create_cycle(
    client: TestClient,
    headers: dict[str, str],
    locked: dict[str, Any],
    *,
    seq: int = 1,
    start_at: datetime = CYCLE_START,
    end_at: datetime = CYCLE_END,
) -> dict[str, Any]:
    response = client.post(
        "/api/v1/cycles",
        headers=headers,
        json={
            "goal_id": locked["goal"]["goal_id"],
            "goal_version_id": locked["version"]["version_id"],
            "seq": seq,
            "start_at": start_at.isoformat(),
            "end_at": end_at.isoformat(),
            "budget_minutes": 180,
        },
    )
    assert response.status_code == 201
    return dict(response.json())


def _activate(client: TestClient, headers: dict[str, str], cycle_id: str) -> None:
    response = client.post(f"/api/v1/cycles/{cycle_id}/activate", headers=headers)
    assert response.status_code == 200


def _create_action(client: TestClient, headers: dict[str, str], cycle_id: str, seq: int) -> str:
    response = client.post(
        f"/api/v1/cycles/{cycle_id}/actions",
        headers=headers,
        json={"seq": seq, "title": "跑步 30 分钟", "metric_key": "primary", "duration_min": 30},
    )
    assert response.status_code == 201
    return str(response.json()["action_id"])


def _submit_numeric_evidence(
    client: TestClient, headers: dict[str, str], goal_id: str, cycle_id: str
) -> None:
    captured_at = NOW - timedelta(days=2)
    response = client.post(
        "/api/v1/evidence",
        headers=headers,
        json={
            "goal_id": goal_id,
            "cycle_id": cycle_id,
            "metric_key": "primary",
            "captured_at": captured_at.isoformat(),
            "source_channel": "manual",
            "status": "confirmed",
            "confirmed_at": captured_at.isoformat(),
            "entered_value": 3,
            "value_calc": 3,
            "entered_unit": "count",
            "unit_code": "count",
        },
    )
    assert response.status_code == 201


def test_close_and_review_cycle_then_terminal_state_is_read_only(client: TestClient) -> None:
    headers = _auth(client)
    locked = _lock(client, headers)
    goal_id = str(locked["goal"]["goal_id"])
    cycle = _create_cycle(client, headers, locked)
    cycle_id = str(cycle["cycle_id"])
    _activate(client, headers, cycle_id)
    first_action = _create_action(client, headers, cycle_id, seq=1)
    second_action = _create_action(client, headers, cycle_id, seq=2)
    completed = client.post(f"/api/v1/actions/{first_action}/complete", headers=headers, json={})
    assert completed.status_code == 200
    _submit_numeric_evidence(client, headers, goal_id, cycle_id)

    closing = client.post(f"/api/v1/cycles/{cycle_id}/close", headers=headers)
    assert closing.status_code == 200
    assert closing.json()["state"] == "closing"
    assert closing.json()["closing_until"] is not None

    reviewed = client.post(
        f"/api/v1/cycles/{cycle_id}/review",
        headers=headers,
        json={"rule": {"aggregation": "sum", "minimum_data_points": 1}},
    )
    assert reviewed.status_code == 200
    result = reviewed.json()
    assert result["cycle"]["state"] == "reviewed"
    assert result["review"]["cycle_result"] == "met"
    assert result["confirmed_evidence_count"] == 1
    assert result["data_point_count"] == 1
    assert result["action_count"] == 2
    assert result["completed_action_count"] == 1
    assert result["observed_value"] == 3.0

    stored = client.get(f"/api/v1/cycles/{cycle_id}/review", headers=headers)
    assert stored.status_code == 200
    assert stored.json()["review_id"] == result["review"]["review_id"]

    repeated = client.post(
        f"/api/v1/cycles/{cycle_id}/review",
        headers=headers,
        json={"rule": {"aggregation": "sum", "minimum_data_points": 1}},
    )
    assert repeated.status_code == 409
    assert repeated.json()["error"]["code"] == "cycle_review_rejected"

    late_evidence = client.post(
        "/api/v1/evidence",
        headers=headers,
        json={
            "goal_id": goal_id,
            "cycle_id": cycle_id,
            "metric_key": "primary",
            "captured_at": (NOW - timedelta(days=2)).isoformat(),
            "source_channel": "manual",
            "status": "confirmed",
            "confirmed_at": (NOW - timedelta(days=2)).isoformat(),
        },
    )
    assert late_evidence.status_code == 422
    assert late_evidence.json()["error"]["code"] == "evidence_rejected"
    late_completion = client.post(
        f"/api/v1/actions/{second_action}/complete", headers=headers, json={}
    )
    assert late_completion.status_code == 422
    assert late_completion.json()["error"]["code"] == "action_rejected"


def test_review_requires_ended_closing_cycle(client: TestClient) -> None:
    headers = _auth(client)
    locked = _lock(client, headers)
    cycle = _create_cycle(
        client,
        headers,
        locked,
        start_at=NOW + timedelta(days=1),
        end_at=NOW + timedelta(days=8),
    )
    cycle_id = str(cycle["cycle_id"])
    _activate(client, headers, cycle_id)

    early_close = client.post(f"/api/v1/cycles/{cycle_id}/close", headers=headers)
    assert early_close.status_code == 409
    assert early_close.json()["error"]["code"] == "cycle_review_rejected"

    premature_review = client.post(
        f"/api/v1/cycles/{cycle_id}/review",
        headers=headers,
        json={"rule": {"aggregation": "sum", "minimum_data_points": 1}},
    )
    assert premature_review.status_code == 409
    assert premature_review.json()["error"]["code"] == "cycle_review_rejected"

    frozen = _create_cycle(
        client,
        headers,
        locked,
        seq=2,
        start_at=NOW + timedelta(days=9),
        end_at=NOW + timedelta(days=16),
    )
    frozen_close = client.post(f"/api/v1/cycles/{frozen['cycle_id']}/close", headers=headers)
    assert frozen_close.status_code == 409
    assert frozen_close.json()["error"]["code"] == "cycle_review_rejected"

    missing_review = client.get(f"/api/v1/cycles/{cycle_id}/review", headers=headers)
    assert missing_review.status_code == 404
    assert missing_review.json()["error"]["code"] == "review_not_found"


def test_goal_transitions_validate_closure_and_preserve_history(client: TestClient) -> None:
    headers = _auth(client)
    locked = _lock(client, headers)
    goal_id = str(locked["goal"]["goal_id"])
    path = f"/api/v1/goals/{goal_id}/transitions"
    original = client.get(f"/api/v1/goals/{goal_id}/versions/1", headers=headers)
    assert original.status_code == 200

    backwards = client.post(path, headers=headers, json={"target": "planned"})
    assert backwards.status_code == 409
    assert backwards.json()["error"]["code"] == "goal_transition_rejected"

    missing_closure = client.post(path, headers=headers, json={"target": "archived"})
    assert missing_closure.status_code == 409

    mismatched_closure = client.post(
        path, headers=headers, json={"target": "archived", "closure_type": "expired"}
    )
    assert mismatched_closure.status_code == 409

    archived = client.post(
        path, headers=headers, json={"target": "archived", "closure_type": "archived_at_met"}
    )
    assert archived.status_code == 200
    assert archived.json()["status"] == "archived"
    assert archived.json()["closure_type"] == "archived_at_met"
    assert archived.json()["closed_at"] is not None

    terminal = client.get(f"/api/v1/goals/{goal_id}", headers=headers)
    assert terminal.status_code == 200
    assert terminal.json()["status"] == "archived"

    history = client.get(f"/api/v1/goals/{goal_id}/versions/1", headers=headers)
    assert history.status_code == 200
    assert history.json() == original.json()

    reopened = client.post(path, headers=headers, json={"target": "active"})
    assert reopened.status_code == 409
    assert reopened.json()["error"]["code"] == "goal_transition_rejected"

    other_headers = _auth(client, "bb_other")
    foreign_read = client.get(f"/api/v1/goals/{goal_id}", headers=other_headers)
    foreign_review = client.get(f"/api/v1/cycles/{goal_id}/review", headers=other_headers)
    foreign_transition = client.post(path, headers=other_headers, json={"target": "abandoned"})
    assert foreign_read.status_code == 404
    assert foreign_review.status_code == 404
    assert foreign_transition.status_code == 404
    assert foreign_transition.json()["error"]["code"] == "goal_not_found"
