"""幂等周期任务：到期收口一次、同窗口重复无副作用、提醒上限与失败记录。"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta

from illumination.config.settings import Settings
from illumination.runtime.composition import Runtime
from illumination.runtime.jobs import (
    build_scheduler,
    run_cycle_expiry,
    run_reminders,
    run_review_todos,
)
from illumination.types.enums import (
    CycleResult,
    CycleState,
    GoalIntent,
    GoalRole,
    GoalStatus,
    NotificationStatus,
    ReviewScope,
)
from illumination.types.execution import Cycle, NotificationOutbox, Review
from illumination.types.goal import Goal
from tests.fakes import FakeClock, FakeLLM, InMemoryArtifactStore

NOW = datetime(2026, 11, 16, 4, 0, tzinfo=UTC)
START = NOW - timedelta(days=8)
END = NOW - timedelta(days=1)


class _CycleRepository:
    def __init__(self, cycles: list[Cycle]) -> None:
        self._cycles = {cycle.cycle_id: cycle for cycle in cycles}
        self.fail_on_save = False

    def get(self, cycle_id: str) -> Cycle | None:
        return self._cycles.get(cycle_id)

    def save(self, cycle: Cycle) -> None:
        if self.fail_on_save:
            raise RuntimeError("simulated storage failure")
        self._cycles[cycle.cycle_id] = cycle

    def list_expired_active(self, expired_before: datetime) -> list[Cycle]:
        return sorted(
            (
                cycle
                for cycle in self._cycles.values()
                if cycle.state is CycleState.ACTIVE and cycle.end_at <= expired_before
            ),
            key=lambda cycle: cycle.cycle_id,
        )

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
    def __init__(self) -> None:
        self.enqueued: list[NotificationOutbox] = []

    def enqueue(self, notification: NotificationOutbox) -> None:
        self.enqueued.append(notification)

    def get(self, notification_id: str) -> NotificationOutbox | None:
        return next((n for n in self.enqueued if n.notification_id == notification_id), None)

    def mark_sent(self, notification_id: str, *, sent_at: datetime) -> None:
        pass

    def mark_failed(self, notification_id: str, *, reason_code: str) -> None:
        pass

    def mark_skipped(self, notification_id: str, *, reason_code: str) -> None:
        pass

    def list_pending(self, *, channel: str | None = None) -> list[NotificationOutbox]:
        return [n for n in self.enqueued if n.status is NotificationStatus.PENDING]


class _UnitOfWork:
    def __init__(
        self,
        cycles: list[Cycle],
        goals: dict[str, Goal],
        reviewed: set[str] | None = None,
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


def _cycle(*, state: CycleState, end_at: datetime, seq: int = 1) -> Cycle:
    goal_id = str(uuid.uuid4())
    cycle = Cycle(
        cycle_id=str(uuid.uuid4()),
        goal_id=goal_id,
        goal_version_id=str(uuid.uuid4()),
        seq=seq,
        state=state,
        start_at=START,
        end_at=end_at,
        closing_until=end_at + timedelta(days=1) if state is CycleState.CLOSING else None,
    )
    goal = Goal(
        goal_id=goal_id,
        user_id="user-test",
        name_final=f"目标-{seq}",
        intent=GoalIntent.ADVANCE,
        role=GoalRole.PRIMARY,
        status=GoalStatus.PLANNED,
    )
    CYCLES_BY_ID[cycle.cycle_id] = cycle
    GOALS_BY_ID[goal_id] = goal
    return cycle


def test_cycle_expiry_closes_each_expired_cycle_exactly_once() -> None:
    expired = _cycle(state=CycleState.ACTIVE, end_at=END)
    upcoming = _cycle(state=CycleState.ACTIVE, end_at=NOW + timedelta(days=1), seq=2)
    clock = FakeClock(NOW)
    uow = _UnitOfWork([expired, upcoming], GOALS_BY_ID)

    first = run_cycle_expiry(uow, now=clock.now())
    second = run_cycle_expiry(uow, now=clock.now())

    assert first.status == "succeeded"
    assert first.processed == 1
    assert first.affected == 1
    assert second.affected == 0
    assert second.job_run_id == first.job_run_id
    assert uow.commits == 1
    closed = uow.cycles.get(expired.cycle_id)
    assert closed is not None and closed.state is CycleState.CLOSING
    assert closed.closing_until == expired.end_at + timedelta(days=1)
    assert uow.cycles.get(upcoming.cycle_id).state is CycleState.ACTIVE  # type: ignore[union-attr]


def test_cycle_expiry_without_active_cycles_is_noop() -> None:
    uow = _UnitOfWork([], GOALS_BY_ID)

    result = run_cycle_expiry(uow, now=NOW)

    assert result.status == "succeeded"
    assert result.processed == 0
    assert result.affected == 0
    assert uow.commits == 0


def test_review_todos_repeat_same_window_without_new_artifacts() -> None:
    pending = _cycle(state=CycleState.CLOSING, end_at=END)
    reviewed = _cycle(state=CycleState.CLOSING, end_at=END, seq=2)
    uow = _UnitOfWork([pending, reviewed], GOALS_BY_ID, reviewed={reviewed.cycle_id})
    store = InMemoryArtifactStore()

    first = run_review_todos(uow, store, now=NOW)
    second = run_review_todos(uow, store, now=NOW)

    assert first.affected == 1
    assert first.output_ref is not None
    assert second.output_ref is not None
    assert second.output_ref.artifact_id == first.output_ref.artifact_id
    assert second.job_run_id == first.job_run_id
    assert len(store.items) == 1
    payload = json.loads(store.read(first.output_ref.artifact_id))
    assert [todo["cycle_id"] for todo in payload["todos"]] == [pending.cycle_id]


def test_reminders_respect_daily_cap_and_repeat_without_new_artifacts() -> None:
    first_cycle = _cycle(state=CycleState.CLOSING, end_at=END)
    second_cycle = _cycle(state=CycleState.CLOSING, end_at=END, seq=2)
    uow = _UnitOfWork([first_cycle, second_cycle], GOALS_BY_ID)
    store = InMemoryArtifactStore()

    first = run_reminders(uow, store, now=NOW, daily_limit=1)
    second = run_reminders(uow, store, now=NOW, daily_limit=1)

    assert first.processed == 2
    assert first.reminders == 1
    assert first.truncated is True
    assert first.output_ref is not None and second.output_ref is not None
    assert second.output_ref.artifact_id == first.output_ref.artifact_id
    assert len(store.items) == 1
    payload = json.loads(store.read(first.output_ref.artifact_id))
    assert len(payload["reminders"]) == 1
    assert payload["reminders"][0]["kind"] == "review_pending"


def test_failed_job_returns_stable_error_and_rolls_back() -> None:
    expired = _cycle(state=CycleState.ACTIVE, end_at=END)
    uow = _UnitOfWork([expired], GOALS_BY_ID)
    uow.cycles.fail_on_save = True

    result = run_cycle_expiry(uow, now=NOW)

    assert result.status == "failed"
    assert result.error_code == "job_execution_failed"
    assert uow.rollbacks == 1
    assert uow.cycles.get(expired.cycle_id).state is CycleState.ACTIVE  # type: ignore[union-attr]


def test_scheduler_registers_three_jobs_without_starting() -> None:
    settings = Settings(_env_file=None, openai_api_key="sk-test-secret")
    runtime = Runtime(
        llm=FakeLLM([]),
        clock=FakeClock(NOW),
        store=InMemoryArtifactStore(),
        uow_factory=lambda: _UnitOfWorkContext(),
    )

    scheduler = build_scheduler(runtime, settings)

    assert scheduler.running is False
    jobs = {job.id: job for job in scheduler.get_jobs()}
    assert set(jobs) == {"cycle_expiry", "review_todos", "reminders"}
    assert all(job.max_instances == 1 for job in jobs.values())
    result = jobs["cycle_expiry"].func()
    assert result.status == "succeeded"


class _UnitOfWorkContext:
    def __enter__(self) -> _UnitOfWork:
        self.uow = _UnitOfWork([], GOALS_BY_ID)
        return self.uow

    def __exit__(self, *args: object) -> None:
        return None
