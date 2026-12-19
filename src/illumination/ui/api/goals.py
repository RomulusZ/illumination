"""Intent creation, readiness, goal locking, snapshots, and withdrawal."""

import uuid
from collections.abc import Iterator
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Request, Response, status
from pydantic import field_validator

from illumination.runtime.composition import Runtime
from illumination.service.errors import ConfigurationError, GoalNotFoundError, IntentNotFoundError
from illumination.service.goal_closure import transition_goal
from illumination.service.goal_lifecycle import GoalLockResult, lock_goal
from illumination.service.readiness import ReadinessAnswers, ReadinessResult, assess_readiness
from illumination.types.base import IlluminationModel
from illumination.types.enums import GoalStatus
from illumination.types.goal import (
    Goal,
    GoalSnapshot,
    GoalVersion,
    GoalVersionCreate,
    Intent,
    IntentCreate,
)
from illumination.types.ports import UnitOfWorkPort
from illumination.ui.api.auth import CSRFSessionDependency, SessionDependency

router = APIRouter(prefix="/api/v1", tags=["goals"])


class GoalLockRequest(IlluminationModel):
    goal: Goal
    version: GoalVersionCreate
    readiness: ReadinessAnswers

    @field_validator("goal")
    @classmethod
    def validate_goal_id(cls, goal: Goal) -> Goal:
        try:
            uuid.UUID(goal.goal_id)
        except ValueError as exc:
            raise ValueError("goal_id 必须是 UUID") from exc
        return goal


def get_runtime(request: Request) -> Runtime:
    return request.app.state.runtime


RuntimeDependency = Annotated[Runtime, Depends(get_runtime)]


def get_unit_of_work(request: Request) -> Iterator[UnitOfWorkPort]:
    runtime = get_runtime(request)
    if runtime.uow_factory is None:
        raise ConfigurationError("目标仓储未装配")
    with runtime.uow_factory() as uow:
        yield uow


UnitOfWorkDependency = Annotated[UnitOfWorkPort, Depends(get_unit_of_work)]


@router.post("/intents", response_model=Intent, status_code=status.HTTP_201_CREATED)
def create_intent(
    payload: IntentCreate,
    session: CSRFSessionDependency,
    uow: UnitOfWorkDependency,
) -> Intent:
    """Create a persistent intent owned by the current user."""
    intent = Intent(
        intent_id=str(uuid.uuid4()),
        user_id=session.user_id,
        **payload.model_dump(),
    )
    uow.intents.add(intent)
    uow.commit()
    return intent


@router.get("/intents/{intent_id}", response_model=Intent)
def read_intent(
    intent_id: str,
    session: SessionDependency,
    uow: UnitOfWorkDependency,
) -> Intent:
    """Read an intent that belongs to the current user."""
    intent = uow.intents.get_owned(session.user_id, intent_id)
    if intent is None:
        raise IntentNotFoundError(f"intent {intent_id} 不存在")
    return intent


@router.post("/readiness", response_model=ReadinessResult)
def readiness(payload: ReadinessAnswers, _session: CSRFSessionDependency) -> ReadinessResult:
    return assess_readiness(payload)


@router.post("/goals/lock", response_model=GoalLockResult, status_code=status.HTTP_201_CREATED)
def lock(
    payload: GoalLockRequest,
    response: Response,
    session: CSRFSessionDependency,
    runtime: RuntimeDependency,
    uow: UnitOfWorkDependency,
) -> GoalLockResult:
    now = runtime.clock.now()
    goal = payload.goal.model_copy(
        update={
            "current_version": 1,
            "started_at": now if payload.goal.status is GoalStatus.ACTIVE else None,
            "closed_at": None,
            "closure_type": None,
        }
    )
    version_input = payload.version.model_copy(update={"effective_at": now})
    version = GoalVersion(
        **version_input.model_dump(),
        goal_id=goal.goal_id,
        version_no=1,
        version_id=str(uuid.uuid4()),
    )
    uow.users.ensure(user_id=session.user_id, display_name=session.display_name)
    result = lock_goal(
        uow,
        user_id=session.user_id,
        goal=goal,
        version=version,
        readiness=assess_readiness(payload.readiness),
        locked_on=now.date(),
    )
    if not result.created:
        response.status_code = status.HTTP_200_OK
    return result


@router.get("/goals/current", response_model=GoalSnapshot)
def current_goal(session: SessionDependency, uow: UnitOfWorkDependency) -> GoalSnapshot:
    goal = uow.goals.find_active_primary(session.user_id)
    if goal is None:
        raise GoalNotFoundError("当前目标不存在")
    version = uow.goals.get_version(goal.goal_id, goal.current_version)
    if version is None:
        raise GoalNotFoundError("当前目标版本不存在")
    return GoalSnapshot(goal=goal, version=version)


@router.get("/goals/{goal_id}/versions/{version_no}", response_model=GoalVersion)
def goal_version(
    goal_id: uuid.UUID,
    version_no: Annotated[int, Path(ge=1)],
    session: SessionDependency,
    uow: UnitOfWorkDependency,
) -> GoalVersion:
    goal = uow.goals.get_owned(session.user_id, str(goal_id))
    if goal is None:
        raise GoalNotFoundError(f"goal {goal_id} 不存在")
    version = uow.goals.get_version(str(goal_id), version_no)
    if version is None:
        raise GoalNotFoundError("目标版本不存在")
    return version


@router.post("/goals/{goal_id}/withdraw", response_model=Goal)
def withdraw(
    goal_id: uuid.UUID,
    session: CSRFSessionDependency,
    runtime: RuntimeDependency,
    uow: UnitOfWorkDependency,
) -> Goal:
    uow.users.ensure(user_id=session.user_id, display_name=session.display_name)
    return transition_goal(
        uow,
        user_id=session.user_id,
        goal_id=str(goal_id),
        target=GoalStatus.WITHDRAWN,
        transitioned_at=runtime.clock.now(),
    )
