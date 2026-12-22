"""通知 outbox：同窗口去重、上限截断、pending/skipped 状态、未配置通道显式原因。"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta

from illumination.runtime.jobs import run_reminders
from illumination.types.enums import (
    CycleResult,
    CycleState,
    GoalIntent,
    GoalRole,
    GoalStatus,
    NotificationChannel,
    NotificationStatus,
    ReviewScope,
)
from illumination.types.execution import Cycle, NotificationOutbox, Review
from illumination.types.goal import Goal
from tests.fakes import InMemoryArtifactStore

NOW = datetime(2026, 11, 16, 4, 0, tzinfo=UTC)
START = NOW - timedelta(days=8)
END = NOW - timedelta(days=1)


class _CycleRepository:
    def __init__(self, cycles: list[Cycle]) -> None:
        self._cycles = {cycle.cycle_id: cycle for cycle in cycles}

    def list_closing(self) -> list[Cycle]:
        return sorted(
            (cycle for cycle in self._cycles.values() if cycle.state is CycleState.CLOSING),
            key=lambda cycle: cycle.cycle_id,
        )


class _ReviewRepository:
    def __init__(self, reviewed_cycle_ids: set[str]) -> None:
        self._reviewed = reviewed_cycle_ids

    def get_by_cycle(self, cycle_id: str) -> Review | None:
        if cycle_id not in self._reviewed:
            return None
        cycle = CYCLES_BY_ID[cycle_id]
        return Review(
            review_id=str(uuid.uuid4()),
            goal_id=cycle.goal_id,
            scope=ReviewScope.CYCLE,
            cycle_id=cycle_id,
            cycle_result=CycleResult.MET,
            milestone_reached=True,
        )


class _GoalRepository:
    def __init__(self, goals: dict[str, Goal]) -> None:
        self._goals = goals

    def get(self, goal_id: str) -> Goal | None:
        return self._goals.get(goal_id)


class _OutboxRepository:
    """最小 outbox fake：记录所有 enqueue 调用。"""

    def __init__(self) -> None:
        self.enqueued: list[NotificationOutbox] = []

    def enqueue(self, notification: NotificationOutbox) -> None:
        self.enqueued.append(notification)

    def get(self, notification_id: str) -> NotificationOutbox | None:
        for n in self.enqueued:
            if n.notification_id == notification_id:
                return n
        return None

    def mark_sent(self, notification_id: str, *, sent_at: datetime) -> None:
        for n in self.enqueued:
            if n.notification_id == notification_id:
                object.__setattr__(n, "status", NotificationStatus.SENT)
                object.__setattr__(n, "sent_at", sent_at)
                return

    def mark_failed(self, notification_id: str, *, reason_code: str) -> None:
        for n in self.enqueued:
            if n.notification_id == notification_id:
                object.__setattr__(n, "status", NotificationStatus.FAILED)
                object.__setattr__(n, "reason_code", reason_code)
                return

    def mark_skipped(self, notification_id: str, *, reason_code: str) -> None:
        for n in self.enqueued:
            if n.notification_id == notification_id:
                object.__setattr__(n, "status", NotificationStatus.SKIPPED)
                object.__setattr__(n, "reason_code", reason_code)
                return

    def list_pending(self, *, channel: str | None = None) -> list[NotificationOutbox]:
        pending = [n for n in self.enqueued if n.status is NotificationStatus.PENDING]
        if channel is not None:
            pending = [n for n in pending if n.channel.value == channel]
        return pending


class _UnitOfWork:
    def __init__(
        self, cycles: list[Cycle], goals: dict[str, Goal], reviewed: set[str] | None = None
    ) -> None:
        self.cycles = _CycleRepository(cycles)
        self.reviews = _ReviewRepository(reviewed or set())
        self.goals = _GoalRepository(goals)
        self.notifications = _OutboxRepository()
        self.commits = 0
        self.rollbacks = 0

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1


CYCLES_BY_ID: dict[str, Cycle] = {}
GOALS_BY_ID: dict[str, Goal] = {}


def _seed(*, n_closing: int, user_id: str = "user-1") -> tuple[list[Cycle], dict[str, Goal]]:
    cycles: list[Cycle] = []
    goals: dict[str, Goal] = {}
    for i in range(n_closing):
        goal_id = str(uuid.uuid4())
        cycle_id = str(uuid.uuid4())
        goal = Goal(
            goal_id=goal_id,
            user_id=user_id,
            name_final=f"目标-{i}",
            intent=GoalIntent.ADVANCE,
            role=GoalRole.PRIMARY,
            status=GoalStatus.PLANNED,
        )
        cycle = Cycle(
            cycle_id=cycle_id,
            goal_id=goal_id,
            goal_version_id=str(uuid.uuid4()),
            seq=i + 1,
            state=CycleState.CLOSING,
            start_at=START,
            end_at=END,
            closing_until=END + timedelta(days=1),
        )
        cycles.append(cycle)
        goals[goal_id] = goal
        CYCLES_BY_ID[cycle_id] = cycle
        GOALS_BY_ID[goal_id] = goal
    return cycles, goals


def test_reminders_enqueue_outbox_with_pending_status_when_channel_configured() -> None:
    cycles, goals = _seed(n_closing=2)
    uow = _UnitOfWork(cycles, goals)
    store = InMemoryArtifactStore()

    result = run_reminders(uow, store, now=NOW, daily_limit=5, webhook_configured=True)

    assert result.status == "succeeded"
    assert result.reminders == 2
    assert result.truncated is False
    assert len(uow.notifications.enqueued) == 2
    assert uow.commits == 1

    for notif in uow.notifications.enqueued:
        assert notif.status is NotificationStatus.PENDING
        assert notif.channel is NotificationChannel.WEBHOOK
        assert notif.reason_code is None
        assert notif.kind == "review_pending"
        assert notif.user_id == "user-1"
        assert notif.created_at == NOW


def test_reminders_enqueue_outbox_with_skipped_status_when_channel_not_configured() -> None:
    cycles, goals = _seed(n_closing=2)
    uow = _UnitOfWork(cycles, goals)
    store = InMemoryArtifactStore()

    result = run_reminders(uow, store, now=NOW, daily_limit=5, webhook_configured=False)

    assert result.status == "succeeded"
    assert result.reminders == 2
    assert len(uow.notifications.enqueued) == 2

    for notif in uow.notifications.enqueued:
        assert notif.status is NotificationStatus.SKIPPED
        assert notif.reason_code == "channel_not_configured"


def test_reminders_respect_daily_cap_and_outbox_is_truncated_same() -> None:
    cycles, goals = _seed(n_closing=3)
    uow = _UnitOfWork(cycles, goals)
    store = InMemoryArtifactStore()

    result = run_reminders(uow, store, now=NOW, daily_limit=2, webhook_configured=True)

    assert result.reminders == 2
    assert result.truncated is True
    assert len(uow.notifications.enqueued) == 2
    # artifact payload 同样截断
    payload = json.loads(store.read(result.output_ref.artifact_id))  # type: ignore[union-attr]
    assert len(payload["reminders"]) == 2
    assert payload["truncated"] is True


def test_reminders_same_window_produces_dedupe_key_reusing_window() -> None:
    cycles, goals = _seed(n_closing=2)
    uow = _UnitOfWork(cycles, goals)
    store = InMemoryArtifactStore()

    run_reminders(uow, store, now=NOW, daily_limit=5, webhook_configured=True)
    run_reminders(uow, store, now=NOW, daily_limit=5, webhook_configured=True)

    # dedupe_key 含窗口，同窗口内 cycle_id 相同 → 同 dedupe_key
    # 测试用 fake 没实现真正去重，但 dedupe_key 生成应包含窗口
    keys = sorted(n.dedupe_key for n in uow.notifications.enqueued)
    # 两条 cycle 产生两个不同的 dedupe_key（cycle_id 不同）
    # dedupe_key 格式 review_pending:{cycle_id}:{YYYYMMDDTHH}
    assert all(NOW.strftime("%Y%m%dT%H") in key for key in keys)
    assert len(keys) == 4  # 2 cycles × 2 runs，fake 没去重
