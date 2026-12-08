"""P0 端到端旅程：登录 → 对话锁定 → 激活 → 完成动作 → 证据 → Review → 关闭。"""

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from illumination.config.settings import Settings
from illumination.ui.api.app import create_app
from tests.api.test_agent_sse import (
    _auth,
    _events,
    _intake_payload,
    _request_payload,
    _stream,
)
from tests.fakes import FakeClock, FakeLLM

NOW = datetime(2026, 11, 16, 4, 0, tzinfo=UTC)
CYCLE_START = NOW - timedelta(days=8)
CYCLE_END = NOW - timedelta(days=1)


@pytest.fixture()
def client(session: Session, schema_database_url: str, tmp_path: Path) -> Iterator[TestClient]:
    del session  # 共享 fixture 在每个测试后清理已提交数据。
    settings = Settings(
        _env_file=None,
        illumination_database_url=schema_database_url,
        illumination_invite_codes="bb_test=测试用户",
        illumination_workspace_root=tmp_path,
        openai_api_key="sk-test-secret",
    )
    app = create_app(settings, stub=True)
    app.state.runtime = replace(
        app.state.runtime, llm=FakeLLM([_intake_payload()]), clock=FakeClock(NOW)
    )
    with TestClient(app) as test_client:
        yield test_client


def _database_counts(database_url: str) -> dict[str, int]:
    engine = create_engine(database_url)
    with engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT "
                "(SELECT count(*) FROM goals WHERE status = 'active') AS active_goals, "
                "(SELECT count(*) FROM cycles) AS cycles, "
                "(SELECT count(*) FROM cycles WHERE state = 'active') AS active_cycles, "
                "(SELECT count(*) FROM actions WHERE status = 'done') AS done_actions, "
                "(SELECT count(*) FROM evidences WHERE status = 'confirmed') AS confirmed, "
                "(SELECT count(*) FROM goal_versions) AS versions, "
                "(SELECT count(*) FROM reviews) AS reviews"
            )
        ).one()
    return dict(row._mapping)


def test_p0_journey_from_login_to_reviewed_cycle(
    client: TestClient, schema_database_url: str
) -> None:
    headers = _auth(client)

    # 对话：SSE start → done；就绪度 L3，锁定在图内完成。
    status, raw = _stream(
        client, "POST", "/api/v1/agent/intake", headers=headers, json=_request_payload()
    )
    assert status == 200
    events = _events(raw)
    assert [name for name, _ in events] == ["start", "done"]
    done = events[1][1]
    assert done["status"] == "locked"
    assert done["lock_created"] is True
    assert done["readiness"]["level"] == "L3"
    assert done["readiness"]["missing_fields"] == []
    assert done["readiness"]["stop_lock"] is False
    goal_id = str(done["goal_id"])
    version_id = str(done["version_id"])

    current = client.get("/api/v1/goals/current", headers=headers)
    assert current.status_code == 200
    assert current.json()["goal"]["goal_id"] == goal_id
    assert current.json()["version"]["version_no"] == 1

    # 激活 Cycle：单 active。
    cycle_response = client.post(
        "/api/v1/cycles",
        headers=headers,
        json={
            "goal_id": goal_id,
            "goal_version_id": version_id,
            "seq": 1,
            "start_at": CYCLE_START.isoformat(),
            "end_at": CYCLE_END.isoformat(),
            "budget_minutes": 180,
        },
    )
    assert cycle_response.status_code == 201
    cycle_id = str(cycle_response.json()["cycle_id"])
    activated = client.post(f"/api/v1/cycles/{cycle_id}/activate", headers=headers)
    assert activated.status_code == 200
    assert activated.json()["state"] == "active"

    # 创建并完成 Action；重复完成幂等。
    action_response = client.post(
        f"/api/v1/cycles/{cycle_id}/actions",
        headers=headers,
        json={"seq": 1, "title": "跑步 30 分钟", "metric_key": "primary", "duration_min": 30},
    )
    assert action_response.status_code == 201
    action_id = str(action_response.json()["action_id"])
    completed = client.post(f"/api/v1/actions/{action_id}/complete", headers=headers, json={})
    assert completed.status_code == 200
    assert completed.json()["already_completed"] is False
    replayed = client.post(f"/api/v1/actions/{action_id}/complete", headers=headers, json={})
    assert replayed.json()["already_completed"] is True

    # 提交证据：数值 confirmed，计数为 1。
    captured_at = NOW - timedelta(days=2)
    evidence = client.post(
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
    assert evidence.status_code == 201
    assert evidence.json()["confirmed_count"] == 1

    # Review → 关闭：active → closing → reviewed。
    closing = client.post(f"/api/v1/cycles/{cycle_id}/close", headers=headers)
    assert closing.status_code == 200
    assert closing.json()["state"] == "closing"
    reviewed = client.post(
        f"/api/v1/cycles/{cycle_id}/review",
        headers=headers,
        json={"rule": {"aggregation": "sum", "minimum_data_points": 1}},
    )
    assert reviewed.status_code == 200
    result = reviewed.json()
    assert result["cycle"]["state"] == "reviewed"
    assert result["review"]["cycle_result"] == "met"
    assert result["observed_value"] == 3.0
    assert result["completed_action_count"] == 1
    stored = client.get(f"/api/v1/cycles/{cycle_id}/review", headers=headers)
    assert stored.json()["review_id"] == result["review"]["review_id"]

    # 历史版本可读取且未被覆盖。
    history = client.get(f"/api/v1/goals/{goal_id}/versions/1", headers=headers)
    assert history.status_code == 200
    assert history.json()["version_id"] == version_id

    # 数据库终态：1 个 active Goal、1 个已收口 Cycle、1 条 confirmed 证据、版本只追加。
    counts = _database_counts(schema_database_url)
    assert counts == {
        "active_goals": 1,
        "cycles": 1,
        "active_cycles": 0,
        "done_actions": 1,
        "confirmed": 1,
        "versions": 1,
        "reviews": 1,
    }
