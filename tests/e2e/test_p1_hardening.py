"""P1 端到端旅程：登录 → 重启应用旧 token 有效 → Intent 可读 → 提醒 outbox → 投递状态可查。"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from illumination.config.settings import Settings
from illumination.runtime.jobs import deliver_outbox_notifications, run_reminders
from illumination.types.execution import NotificationOutbox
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


class _SuccessNotifier:
    def deliver(self, notification: NotificationOutbox) -> bool:
        return True


@pytest.fixture()
def settings(session: Session, schema_database_url: str, tmp_path: Path) -> Settings:
    del session  # 共享 fixture 在每个测试后清理已提交数据。
    return Settings(
        _env_file=None,
        illumination_database_url=schema_database_url,
        illumination_invite_codes="bb_test=测试用户",
        illumination_workspace_root=tmp_path,
        openai_api_key="sk-test-secret",
    )


def _boot(settings: Settings) -> TestClient:
    app = create_app(settings, stub=True)
    app.state.runtime = replace(
        app.state.runtime, llm=FakeLLM([_intake_payload()]), clock=FakeClock(NOW)
    )
    return TestClient(app)


def _close_cycle_with_reminder(client: TestClient, headers: dict[str, str]) -> str:
    """锁定 Goal、创建并收口一个待评估 Cycle；为提醒任务提供对象。"""
    status, raw = _stream(
        client, "POST", "/api/v1/agent/intake", headers=headers, json=_request_payload()
    )
    assert status == 200, raw
    events = _events(raw)
    assert [name for name, _ in events] == ["start", "done"]
    done = events[1][1]
    assert done["status"] == "locked"
    goal_id = str(done["goal_id"])
    version_id = str(done["version_id"])

    cycle = client.post(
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
    assert cycle.status_code == 201, cycle.text
    cycle_id = str(cycle.json()["cycle_id"])
    assert client.post(f"/api/v1/cycles/{cycle_id}/activate", headers=headers).status_code == 200
    closed = client.post(f"/api/v1/cycles/{cycle_id}/close", headers=headers)
    assert closed.status_code == 200, closed.text
    assert closed.json()["state"] == "closing"
    return cycle_id


def test_p1_hardening_journey(settings: Settings) -> None:
    with _boot(settings) as first:
        headers = _auth(first)
        created = first.post(
            "/api/v1/intents",
            json={"statement": "每天跑步 30 分钟", "situation": "重启后仍可读"},
            headers=headers,
        )
        assert created.status_code == 201, created.text
        intent_id = created.json()["intent_id"]

        _close_cycle_with_reminder(first, headers)

        runtime = first.app.state.runtime
        assert runtime.uow_factory is not None
        with runtime.uow_factory() as uow:
            reminder = run_reminders(
                uow, runtime.store, now=NOW, daily_limit=10, webhook_configured=True
            )
        assert reminder.status == "succeeded"
        assert reminder.reminders == 1

    # 模拟重启：同一持久库重建应用，旧 token 仍有效。
    with _boot(settings) as restarted:
        fetched = restarted.get(f"/api/v1/intents/{intent_id}", headers=headers)
        assert fetched.status_code == 200, fetched.text
        assert fetched.json()["statement"] == "每天跑步 30 分钟"

        listed = restarted.get("/api/v1/notifications", headers=headers)
        assert listed.status_code == 200, listed.text
        assert len(listed.json()) == 1
        notification = listed.json()[0]
        assert notification["status"] == "pending"
        assert notification["kind"] == "review_pending"
        assert notification["channel"] == "webhook"

        # 同窗口重复提醒不产生第二条 outbox 记录。
        runtime = restarted.app.state.runtime
        assert runtime.uow_factory is not None
        with runtime.uow_factory() as uow:
            duplicate = run_reminders(
                uow, runtime.store, now=NOW, daily_limit=10, webhook_configured=True
            )
        assert duplicate.status == "succeeded"
        assert len(restarted.get("/api/v1/notifications", headers=headers).json()) == 1

        # 投递成功后状态可查；通道只有单 webhook，不虚报多通道。
        with runtime.uow_factory() as uow:
            delivered = deliver_outbox_notifications(uow, _SuccessNotifier(), now=NOW)
        assert delivered.status == "succeeded"
        assert delivered.affected == 1

        after = restarted.get("/api/v1/notifications", headers=headers)
        assert after.status_code == 200, after.text
        sent = after.json()[0]
        assert sent["notification_id"] == notification["notification_id"]
        assert sent["status"] == "sent"
        assert sent["sent_at"] is not None
