"""Cycle planning, activation, current-cycle reads, and observable actions."""

import uuid
from collections.abc import Iterator
from datetime import datetime
from typing import Annotated, Self

from fastapi import APIRouter, Depends, Request, status
from pydantic import Field, model_validator

from illumination.runtime.composition import Runtime
from illumination.service.action_service import (
    ActionCompletionResult,
    complete_action,
    plan_action,
)
from illumination.service.cycle_service import activate_cycle, plan_cycle
from illumination.service.errors import (
    ActionNotFoundError,
    ConfigurationError,
    CycleNotFoundError,
    GoalNotFoundError,
)
from illumination.types.base import IlluminationModel
from illumination.types.enums import ActionType, MetricKey
from illumination.types.execution import Action, Cycle
from illumination.types.ports import UnitOfWorkPort
from illumination.ui.api.auth import CSRFSessionDependency, SessionDependency

router = APIRouter(prefix="/api/v1", tags=["cycles"])


class CyclePlanRequest(IlluminationModel):
    """Client-owned planning fields; identity and state stay server-owned."""

    goal_id: uuid.UUID
    goal_version_id: uuid.UUID
    seq: int = Field(ge=1)
    start_at: datetime
    end_at: datetime
    budget_minutes: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def validate_window(self) -> Self:
        if self.end_at <= self.start_at:
            raise ValueError("end_at 必须晚于 start_at")
        return self


class ActionPlanRequest(IlluminationModel):
    """Action input scoped by the cycle path, not client-supplied ownership."""

    seq: int = Field(ge=1)
    title: str = Field(min_length=1)
    metric_key: MetricKey | None = None
    action_type: ActionType = ActionType.ONCE
    duration_min: int = Field(gt=0)
    is_deferred: bool = False


class ActionCompleteRequest(IlluminationModel):
    """Empty closed body: completion time comes from the server clock."""


def get_runtime(request: Request) -> Runtime:
    return request.app.state.runtime


RuntimeDependency = Annotated[Runtime, Depends(get_runtime)]


def get_unit_of_work(request: Request) -> Iterator[UnitOfWorkPort]:
    runtime = get_runtime(request)
    if runtime.uow_factory is None:
        raise ConfigurationError("执行仓储未装配")
    with runtime.uow_factory() as uow:
        yield uow


UnitOfWorkDependency = Annotated[UnitOfWorkPort, Depends(get_unit_of_work)]


def _owned_cycle(uow: UnitOfWorkPort, *, user_id: str, cycle_id: str) -> Cycle:
    cycle = uow.cycles.get(cycle_id)
    if cycle is None or uow.goals.get_owned(user_id, cycle.goal_id) is None:
        raise CycleNotFoundError(f"cycle {cycle_id} 不存在")
    return cycle


@router.post("/cycles", response_model=Cycle, status_code=status.HTTP_201_CREATED)
def create_cycle(
    payload: CyclePlanRequest,
    session: CSRFSessionDependency,
    uow: UnitOfWorkDependency,
) -> Cycle:
    goal_id = str(payload.goal_id)
    if uow.goals.get_owned(session.user_id, goal_id) is None:
        raise GoalNotFoundError(f"goal {goal_id} 不存在")
    version = uow.goals.get_version_by_id(str(payload.goal_version_id))
    if version is None or version.goal_id != goal_id or version.version_id is None:
        raise GoalNotFoundError("目标版本不存在")
    return plan_cycle(
        uow,
        goal_id=goal_id,
        goal_version_id=version.version_id,
        seq=payload.seq,
        start_at=payload.start_at,
        end_at=payload.end_at,
        budget_minutes=payload.budget_minutes,
    )


@router.post("/cycles/{cycle_id}/activate", response_model=Cycle)
def activate(
    cycle_id: uuid.UUID,
    session: CSRFSessionDependency,
    runtime: RuntimeDependency,
    uow: UnitOfWorkDependency,
) -> Cycle:
    cycle = _owned_cycle(uow, user_id=session.user_id, cycle_id=str(cycle_id))
    return activate_cycle(uow, cycle_id=cycle.cycle_id, activated_at=runtime.clock.now())


@router.get("/cycles/current", response_model=Cycle)
def current_cycle(session: SessionDependency, uow: UnitOfWorkDependency) -> Cycle:
    goal = uow.goals.find_active_primary(session.user_id)
    cycle = uow.cycles.find_active(goal.goal_id) if goal is not None else None
    if cycle is None:
        raise CycleNotFoundError("当前单元不存在")
    return cycle


@router.post(
    "/cycles/{cycle_id}/actions",
    response_model=Action,
    status_code=status.HTTP_201_CREATED,
)
def create_action(
    cycle_id: uuid.UUID,
    payload: ActionPlanRequest,
    session: CSRFSessionDependency,
    uow: UnitOfWorkDependency,
) -> Action:
    cycle = _owned_cycle(uow, user_id=session.user_id, cycle_id=str(cycle_id))
    return plan_action(
        uow,
        cycle_id=cycle.cycle_id,
        seq=payload.seq,
        title=payload.title,
        metric_key=payload.metric_key,
        duration_min=payload.duration_min,
        action_type=payload.action_type,
        is_deferred=payload.is_deferred,
    )


@router.post("/actions/{action_id}/complete", response_model=ActionCompletionResult)
def complete(
    action_id: uuid.UUID,
    _payload: ActionCompleteRequest,
    session: CSRFSessionDependency,
    runtime: RuntimeDependency,
    uow: UnitOfWorkDependency,
) -> ActionCompletionResult:
    action = uow.actions.get(str(action_id))
    if action is None or uow.goals.get_owned(session.user_id, action.goal_id) is None:
        raise ActionNotFoundError(f"action {action_id} 不存在")
    return complete_action(uow, action_id=action.action_id, completed_at=runtime.clock.now())
