"""周期任务仓储查询：到期 active 与 closing 单元按确定性顺序读取。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from illumination.repo.sql_repositories import SqlUnitOfWork
from illumination.types.enums import CycleState
from tests.repo.test_sql_repositories import _cycle, _goal, _user, _version

NOW = datetime(2026, 11, 16, 4, 0, tzinfo=UTC)
START = NOW - timedelta(days=8)
END = NOW - timedelta(days=1)


def test_cycle_job_queries_select_expired_active_and_closing(session: Session) -> None:
    user = _user(session)
    uow = SqlUnitOfWork(session)
    goal = _goal()
    version = _version(goal.goal_id)
    uow.goals.add(user_id=str(user.id), goal=goal)
    uow.goals.append_version(version)

    expired = _cycle(
        goal.goal_id,
        version.version_id,
        state=CycleState.ACTIVE,
        start_at=START,
        end_at=END,
        seq=1,
    )
    closing = _cycle(
        goal.goal_id,
        version.version_id,
        state=CycleState.CLOSING,
        start_at=START,
        end_at=END,
        closing_until=END + timedelta(days=1),
        seq=2,
    )
    upcoming = _cycle(
        goal.goal_id,
        version.version_id,
        state=CycleState.ACTIVE,
        start_at=START,
        end_at=NOW + timedelta(days=1),
        seq=3,
    )
    # 单 active 约束：upcoming 放到另一个用户的另一个目标下。
    other_user = _user(session)
    other_goal = _goal()
    other_version = _version(other_goal.goal_id)
    uow.goals.add(user_id=str(other_user.id), goal=other_goal)
    uow.goals.append_version(other_version)
    upcoming = upcoming.model_copy(
        update={"goal_id": other_goal.goal_id, "goal_version_id": other_version.version_id}
    )

    uow.cycles.add(expired)
    uow.cycles.add(closing)
    uow.cycles.add(upcoming)
    uow.commit()

    expired_rows = uow.cycles.list_expired_active(NOW)
    closing_rows = uow.cycles.list_closing()

    assert [cycle.cycle_id for cycle in expired_rows] == [expired.cycle_id]
    assert [cycle.cycle_id for cycle in closing_rows] == [closing.cycle_id]
    assert uow.cycles.list_expired_active(START) == []
