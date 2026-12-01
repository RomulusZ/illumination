"""Agent intake SSE streams: event order, single done, typed error, resync."""

import json
import uuid
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from illumination.config.settings import Settings
from illumination.ui.api.app import create_app
from tests.fakes import FakeClock, FakeLLM

NOW = datetime(2026, 11, 16, 4, 0, tzinfo=UTC)
USER_TEXT = "用户原文：SSE 事件不得泄露这段输入"
MODEL_BODY = "模型回述正文：只落 artifact，不进入事件流"
SUMMARY = "每周跑步三次"


def _intake_payload() -> str:
    return json.dumps(
        {
            "recognition": {
                "statement": "每周跑步三次，每次 30 分钟",
                "situation": "工作日晚间",
                "intended_start_date": "2026-11-16",
            },
            "questions": {
                "q1_validity": "这个目标值得投入吗？",
                "q2_availability": "每周能安排三次吗？",
                "q3_failure_plan": "错过一次后如何恢复？",
            },
            "recap": {"message": MODEL_BODY, "missing_fields": [], "assumptions": []},
            "one_line_summary": SUMMARY,
        },
        ensure_ascii=False,
    )


def _make_client(
    schema_database_url: str, tmp_path: Path, llm: FakeLLM
) -> tuple[TestClient, FakeLLM]:
    settings = Settings(
        _env_file=None,
        illumination_database_url=schema_database_url,
        illumination_invite_codes="bb_test=测试用户,bb_other=另一位用户",
        illumination_workspace_root=tmp_path,
        openai_api_key="sk-test-secret",
    )
    app = create_app(settings, stub=True)
    app.state.runtime = replace(app.state.runtime, llm=llm, clock=FakeClock(NOW))
    return TestClient(app), llm


@pytest.fixture()
def llm() -> FakeLLM:
    return FakeLLM([_intake_payload()])


@pytest.fixture()
def client(
    session: Session, schema_database_url: str, tmp_path: Path, llm: FakeLLM
) -> Iterator[TestClient]:
    del session  # The shared fixture truncates committed API data after each test.
    with _make_client(schema_database_url, tmp_path, llm)[0] as test_client:
        yield test_client


def _auth(client: TestClient, invite_code: str = "bb_test") -> dict[str, str]:
    response = client.post("/api/v1/auth/login", json={"invite_code": invite_code})
    assert response.status_code == 200
    client.cookies.clear()
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _request_payload() -> dict[str, Any]:
    goal_id = str(uuid.uuid4())
    return {
        "user_input": USER_TEXT,
        "goal": {
            "goal_id": goal_id,
            "name_final": "每周跑步三次",
            "intent": "advance",
            "role": "primary",
            "status": "active",
        },
        "version": {
            "version_id": str(uuid.uuid4()),
            "goal_id": goal_id,
            "version_no": 1,
            "statement": "每周跑步三次，每次 30 分钟",
            "intent": "advance",
            "role": "primary",
            "feedback_interval_days": 7,
            "interval_source": "user_input",
            "deadline_end": "2027-02-16",
            "has_no_constraints": True,
            "change_kind": "initial",
            "effective_at": NOW.isoformat(),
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
        "answers": {
            "statement": "每周跑步三次，每次 30 分钟",
            "metric_key": "primary",
            "baseline_state": "unknown",
            "target_value": 3,
            "feedback_interval_days": 7,
            "constraints_none": True,
            "q1_validity": "yes",
            "q2_availability": "now",
        },
    }


def _stream(client: TestClient, method: str, url: str, **kwargs: Any) -> tuple[int, str]:
    with client.stream(method, url, **kwargs) as response:
        raw = "".join(response.iter_text())
        return response.status_code, raw


def _events(raw: str) -> list[tuple[str, dict[str, Any]]]:
    events = []
    for block in raw.strip().split("\n\n"):
        if not block.strip():
            continue
        lines = block.splitlines()
        event = next(line[7:] for line in lines if line.startswith("event: "))
        data = json.loads(next(line[6:] for line in lines if line.startswith("data: ")))
        events.append((event, data))
    return events


def test_intake_stream_emits_start_then_exactly_one_done(client: TestClient) -> None:
    headers = _auth(client)
    status, raw = _stream(
        client, "POST", "/api/v1/agent/intake", headers=headers, json=_request_payload()
    )

    assert status == 200
    events = _events(raw)
    assert [name for name, _ in events] == ["start", "done"], raw
    done = events[1][1]
    assert done["status"] == "locked"
    assert done["thread_id"] == events[0][1]["thread_id"]
    assert done["summary"] == SUMMARY
    assert done["lock_created"] is True
    assert USER_TEXT not in raw
    assert MODEL_BODY not in raw

    current = client.get("/api/v1/goals/current", headers=headers)
    assert current.status_code == 200
    assert current.json()["goal"]["goal_id"] == done["goal_id"]


def test_model_failure_emits_error_and_never_done(
    session: Session, schema_database_url: str, tmp_path: Path
) -> None:
    del session
    client, _ = _make_client(schema_database_url, tmp_path, FakeLLM(["not json"]))
    with client:
        headers = _auth(client)
        status, raw = _stream(
            client, "POST", "/api/v1/agent/intake", headers=headers, json=_request_payload()
        )

        assert status == 200
        events = _events(raw)
        assert [name for name, _ in events] == ["start", "error"]
        assert events[1][1]["code"] == "structured_output_invalid"
        assert "done" not in [name for name, _ in events]
        assert client.get("/api/v1/goals/current", headers=headers).status_code == 404


def test_resume_emits_resync_without_new_model_turn(client: TestClient, llm: FakeLLM) -> None:
    headers = _auth(client)
    _, first_raw = _stream(
        client, "POST", "/api/v1/agent/intake", headers=headers, json=_request_payload()
    )
    first = _events(first_raw)
    thread_id = str(first[0][1]["thread_id"])

    status, raw = _stream(
        client, "POST", f"/api/v1/agent/intake/{thread_id}/resume", headers=headers
    )

    assert status == 200
    events = _events(raw)
    assert [name for name, _ in events] == ["resync", "done"], raw
    assert events[0][1]["thread_id"] == thread_id
    assert events[1][1] == first[1][1]
    assert len(llm.requests) == 1

    missing = client.post(f"/api/v1/agent/intake/{uuid.uuid4()}/resume", headers=headers)
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "conversation_not_found"

    other_headers = _auth(client, "bb_other")
    foreign = client.post(f"/api/v1/agent/intake/{thread_id}/resume", headers=other_headers)
    assert foreign.status_code == 404
    assert foreign.json()["error"]["code"] == "conversation_not_found"
