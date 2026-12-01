"""Evidence submission, confirmed counts, and offline sync HTTP flows."""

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


def _build_client(
    schema_database_url: str, tmp_path: Path, *, skew_strategy: str = "clamp_and_warn"
) -> TestClient:
    settings = Settings(
        _env_file=None,
        illumination_database_url=schema_database_url,
        illumination_invite_codes="bb_test=测试用户,bb_other=另一位用户",
        illumination_workspace_root=tmp_path,
        illumination_clock_skew_strategy=skew_strategy,
        openai_api_key="sk-test-secret",
    )
    app = create_app(settings, stub=True)
    app.state.runtime = replace(app.state.runtime, clock=FakeClock(NOW))
    return TestClient(app)


@pytest.fixture()
def client(session: Session, schema_database_url: str, tmp_path: Path) -> Iterator[TestClient]:
    del session  # The shared fixture truncates committed API data after each test.
    with _build_client(schema_database_url, tmp_path) as test_client:
        yield test_client


@pytest.fixture()
def reject_client(
    session: Session, schema_database_url: str, tmp_path: Path
) -> Iterator[TestClient]:
    del session
    with _build_client(schema_database_url, tmp_path, skew_strategy="reject") as test_client:
        yield test_client


def _auth(client: TestClient, invite_code: str = "bb_test") -> dict[str, str]:
    response = client.post("/api/v1/auth/login", json={"invite_code": invite_code})
    assert response.status_code == 200
    client.cookies.clear()
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _lock(client: TestClient, headers: dict[str, str]) -> str:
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
    return str(response.json()["goal"]["goal_id"])


def _confirmed_payload(goal_id: str, *, captured_at: datetime = NOW) -> dict[str, Any]:
    return {
        "goal_id": goal_id,
        "metric_key": "primary",
        "captured_at": captured_at.isoformat(),
        "source_channel": "manual",
        "status": "confirmed",
        "confirmed_at": captured_at.isoformat(),
        "note": "跑步 30 分钟",
    }


def _candidate_payload(goal_id: str) -> dict[str, Any]:
    return {
        "goal_id": goal_id,
        "metric_key": "primary",
        "captured_at": NOW.isoformat(),
        "source_channel": "device",
        "status": "candidate",
        "expires_at": (NOW + timedelta(hours=24)).isoformat(),
        "source_device": "watch",
        "external_id": "device-event-1",
    }


def _confirmed_count(client: TestClient, headers: dict[str, str], goal_id: str) -> int:
    response = client.get(f"/api/v1/goals/{goal_id}/evidence/confirmed-count", headers=headers)
    assert response.status_code == 200
    return int(response.json()["confirmed_count"])


def test_idempotency_key_replay_returns_original_evidence(client: TestClient) -> None:
    headers = _auth(client)
    goal_id = _lock(client, headers)
    payload = _confirmed_payload(goal_id)

    first = client.post(
        "/api/v1/evidence", headers={**headers, "Idempotency-Key": "key-1"}, json=payload
    )
    replay = client.post(
        "/api/v1/evidence", headers={**headers, "Idempotency-Key": "key-1"}, json=payload
    )

    assert first.status_code == 201
    assert first.json()["already_recorded"] is False
    assert first.json()["confirmed_count"] == 1
    assert replay.status_code == 200
    assert replay.json()["already_recorded"] is True
    assert replay.json()["evidence"]["evidence_id"] == first.json()["evidence"]["evidence_id"]
    assert replay.json()["confirmed_count"] == 1
    assert _confirmed_count(client, headers, goal_id) == 1


def test_client_op_replay_and_candidate_evidence_not_counted(client: TestClient) -> None:
    headers = _auth(client)
    goal_id = _lock(client, headers)
    client_op_id = str(uuid.uuid4())
    payload = {**_candidate_payload(goal_id), "client_op_id": client_op_id, "device_id": "watch"}

    first = client.post("/api/v1/evidence", headers=headers, json=payload)
    replay = client.post("/api/v1/evidence", headers=headers, json=payload)

    assert first.status_code == 201
    assert first.json()["evidence"]["status"] == "candidate"
    assert first.json()["confirmed_count"] == 0
    assert replay.status_code == 200
    assert replay.json()["already_recorded"] is True
    assert replay.json()["evidence"]["evidence_id"] == first.json()["evidence"]["evidence_id"]
    assert _confirmed_count(client, headers, goal_id) == 0

    confirmed = client.post("/api/v1/evidence", headers=headers, json=_confirmed_payload(goal_id))
    assert confirmed.status_code == 201
    assert confirmed.json()["confirmed_count"] == 1


def test_cross_user_goal_and_spoofed_user_id_are_rejected(client: TestClient) -> None:
    owner_headers = _auth(client)
    goal_id = _lock(client, owner_headers)
    other_headers = _auth(client, "bb_other")

    cross_user = client.post(
        "/api/v1/evidence", headers=other_headers, json=_confirmed_payload(goal_id)
    )
    spoofed = client.post(
        "/api/v1/evidence",
        headers=other_headers,
        json={**_confirmed_payload(goal_id), "user_id": str(uuid.uuid4())},
    )
    foreign_count = client.get(
        f"/api/v1/goals/{goal_id}/evidence/confirmed-count", headers=other_headers
    )

    assert cross_user.status_code == 422
    assert cross_user.json()["error"]["code"] == "evidence_rejected"
    assert spoofed.status_code == 422
    assert spoofed.json()["error"]["code"] == "invalid_request"
    assert foreign_count.status_code == 404
    assert foreign_count.json()["error"]["code"] == "goal_not_found"


def test_offline_sync_rejects_goal_edit_and_replays_evidence(client: TestClient) -> None:
    headers = _auth(client)
    goal_id = _lock(client, headers)
    evidence_op_id = str(uuid.uuid4())
    operations = [
        {
            "op_type": "edit_goal",
            "client_op_id": str(uuid.uuid4()),
            "device_id": "phone",
            "captured_at": NOW.isoformat(),
            "field": "statement",
            "value": "离线篡改目标",
        },
        {
            "op_type": "submit_evidence",
            "client_op_id": evidence_op_id,
            "device_id": "phone",
            "captured_at": NOW.isoformat(),
            "evidence": _confirmed_payload(goal_id),
        },
    ]

    first = client.post("/api/v1/sync/offline", headers=headers, json={"operations": operations})
    replay = client.post("/api/v1/sync/offline", headers=headers, json={"operations": operations})

    assert first.status_code == 200
    results = first.json()["results"]
    assert results[0]["outcome"] == "rejected"
    assert results[0]["decisions"][0]["reason_code"] == "offline_operation_not_allowed"
    assert results[1]["outcome"] == "applied"
    assert results[1]["result_ref"] is not None
    assert replay.status_code == 200
    replayed = replay.json()["results"][1]
    assert replayed["outcome"] == "duplicate"
    assert replayed["result_ref"] == results[1]["result_ref"]
    assert _confirmed_count(client, headers, goal_id) == 1


def test_offline_sync_clamps_excessive_clock_skew(client: TestClient) -> None:
    headers = _auth(client)
    goal_id = _lock(client, headers)
    skewed_at = NOW + timedelta(hours=2)
    operations = [
        {
            "op_type": "submit_evidence",
            "client_op_id": str(uuid.uuid4()),
            "device_id": "phone",
            "captured_at": skewed_at.isoformat(),
            "evidence": _confirmed_payload(goal_id, captured_at=skewed_at),
        }
    ]

    response = client.post(
        "/api/v1/sync/offline", headers=headers, json={"operations": operations}
    )

    assert response.status_code == 200
    result = response.json()["results"][0]
    assert result["outcome"] == "applied"
    captured = next(item for item in result["decisions"] if item["field"] == "captured_at")
    assert captured["decision"] == "accepted"
    assert captured["reason_code"] == "clock_clamped"


def test_offline_sync_rejects_clock_skew_under_reject_strategy(reject_client: TestClient) -> None:
    headers = _auth(reject_client)
    goal_id = _lock(reject_client, headers)
    skewed_at = NOW + timedelta(hours=2)
    operations = [
        {
            "op_type": "submit_evidence",
            "client_op_id": str(uuid.uuid4()),
            "device_id": "phone",
            "captured_at": skewed_at.isoformat(),
            "evidence": _confirmed_payload(goal_id, captured_at=skewed_at),
        }
    ]

    response = reject_client.post(
        "/api/v1/sync/offline", headers=headers, json={"operations": operations}
    )

    assert response.status_code == 200
    result = response.json()["results"][0]
    assert result["outcome"] == "rejected"
    assert result["decisions"][0]["field"] == "captured_at"
    assert result["decisions"][0]["reason_code"] == "clock_skew_rejected"
    assert _confirmed_count(reject_client, headers, goal_id) == 0
