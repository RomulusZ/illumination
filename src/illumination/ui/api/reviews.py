"""Cycle review closure, goal transitions, and terminal-state history reads."""

import uuid
from collections.abc import Iterator
from typing import Annotated

from fastapi import APIRouter, Depends, Request

from illumination.runtime.composition import Runtime
from illumination.service.errors import (
    ConfigurationError,
    CycleNotFoundError,
    GoalNotFoundError,
    ReviewNotFoundError,
)
from illumination.service.goal_closure import transition_goal
from illumination.service.review_service import (
    CycleReviewResult,
    CycleReviewRule,
    review_cycle,
    start_closing,
)
from illumination.types.base import IlluminationModel
from illumination.types.enums import GoalClosureType, GoalStatus
from illumination.types.execution import Cycle, Review
from illumination.types.goal import Goal
from illumination.types.ports import UnitOfWorkPort
from illumination.ui.api.auth import CSRFSessionDependency, SessionDependency

router = APIRouter(prefix="/api/v1", tags=["reviews"])


class CycleReviewRequest(IlluminationModel):
    """The metric template supplies the verdict rule; the service never guesses."""

    rule: CycleReviewRule
    milestone_reached: bool = False
    summary: str | None = None


class GoalTransitionRequest(IlluminationModel):
    """Client selects the target state; timing stays server-owned."""

    target: GoalStatus
    closure_type: GoalClosureType | None = None


def get_runtime(request: Request) -> Runtime:
    return request.app.state.runtime


RuntimeDependency = Annotated[Runtime, Depends(get_runtime)]


def get_unit_of_work(request: Request) -> Iterator[UnitOfWorkPort]:
    runtime = get_runtime(request)
    if runtime.uow_factory is None:
        raise ConfigurationError("评估仓储未装配")
    with runtime.uow_factory() as uow:
        yield uow


UnitOfWorkDependency = Annotated[UnitOfWorkPort, Depends(get_unit_of_work)]


def _owned_cycle(uow: UnitOfWorkPort, *, user_id: str, cycle_id: str) -> Cycle:
    cycle = uow.cycles.get(cycle_id)
    if cycle is None or uow.goals.get_owned(user_id, cycle.goal_id) is None:
        raise CycleNotFoundError(f"cycle {cycle_id} 不存在")
    return cycle


@router.post("/cycles/{cycle_id}/close", response_model=Cycle)
def close(
    cycle_id: uuid.UUID,
    session: CSRFSessionDependency,
    runtime: RuntimeDependency,
    uow: UnitOfWorkDependency,
) -> Cycle:
    cycle = _owned_cycle(uow, user_id=session.user_id, cycle_id=str(cycle_id))
    return start_closing(uow, cycle_id=cycle.cycle_id, closed_at=runtime.clock.now())


@router.post("/cycles/{cycle_id}/review", response_model=CycleReviewResult)
def review(
    cycle_id: uuid.UUID,
    payload: CycleReviewRequest,
    session: CSRFSessionDependency,
    runtime: RuntimeDependency,
    uow: UnitOfWorkDependency,
) -> CycleReviewResult:
    cycle = _owned_cycle(uow, user_id=session.user_id, cycle_id=str(cycle_id))
    return review_cycle(
        uow,
        cycle_id=cycle.cycle_id,
        reviewed_at=runtime.clock.now(),
        rule=payload.rule,
        milestone_reached=payload.milestone_reached,
        summary=payload.summary,
    )


@router.get("/cycles/{cycle_id}/review", response_model=Review)
def stored_review(
    cycle_id: uuid.UUID, session: SessionDependency, uow: UnitOfWorkDependency
) -> Review:
    cycle = _owned_cycle(uow, user_id=session.user_id, cycle_id=str(cycle_id))
    review = uow.reviews.get_by_cycle(cycle.cycle_id)
    if review is None:
        raise ReviewNotFoundError(f"cycle {cycle.cycle_id} 尚无评估")
    return review


@router.get("/goals/{goal_id}", response_model=Goal)
def goal_detail(goal_id: uuid.UUID, session: SessionDependency, uow: UnitOfWorkDependency) -> Goal:
    goal = uow.goals.get_owned(session.user_id, str(goal_id))
    if goal is None:
        raise GoalNotFoundError(f"goal {goal_id} 不存在")
    return goal


@router.post("/goals/{goal_id}/transitions", response_model=Goal)
def transition(
    goal_id: uuid.UUID,
    payload: GoalTransitionRequest,
    session: CSRFSessionDependency,
    runtime: RuntimeDependency,
    uow: UnitOfWorkDependency,
) -> Goal:
    return transition_goal(
        uow,
        user_id=session.user_id,
        goal_id=str(goal_id),
        target=payload.target,
        transitioned_at=runtime.clock.now(),
        closure_type=payload.closure_type,
    )
