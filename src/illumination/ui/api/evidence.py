"""Evidence submission, confirmed counts, and offline package synchronization."""

import uuid
from collections.abc import Iterator
from datetime import time
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request, Response, status
from pydantic import Field

from illumination.config.settings import Settings
from illumination.runtime.composition import Runtime
from illumination.service.errors import ConfigurationError, GoalNotFoundError
from illumination.service.evidence_service import (
    EvidenceSubmissionResult,
    count_confirmed,
    submit_evidence,
)
from illumination.service.offline_sync import (
    OfflineOperation,
    OfflineSyncResult,
    sync_offline,
)
from illumination.types.base import IlluminationModel
from illumination.types.execution import EvidenceCreate
from illumination.types.ports import UnitOfWorkPort
from illumination.ui.api.auth import CSRFSessionDependency, SessionDependency

router = APIRouter(prefix="/api/v1", tags=["evidence"])


class EvidenceSubmitRequest(EvidenceCreate):
    """Evidence fields plus the optional offline idempotency channel."""

    client_op_id: str | None = None
    device_id: str | None = None


class ConfirmedCountResponse(IlluminationModel):
    goal_id: str
    confirmed_count: int


class OfflineSyncRequest(IlluminationModel):
    """Bounded offline envelope; each operation is adjudicated independently."""

    operations: list[OfflineOperation] = Field(min_length=1, max_length=100)


def get_runtime(request: Request) -> Runtime:
    return request.app.state.runtime


RuntimeDependency = Annotated[Runtime, Depends(get_runtime)]


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


SettingsDependency = Annotated[Settings, Depends(get_settings)]


def get_unit_of_work(request: Request) -> Iterator[UnitOfWorkPort]:
    runtime = get_runtime(request)
    if runtime.uow_factory is None:
        raise ConfigurationError("证据仓储未装配")
    with runtime.uow_factory() as uow:
        yield uow


UnitOfWorkDependency = Annotated[UnitOfWorkPort, Depends(get_unit_of_work)]


@router.post("/evidence", response_model=EvidenceSubmissionResult)
def submit(
    payload: EvidenceSubmitRequest,
    response: Response,
    session: CSRFSessionDependency,
    runtime: RuntimeDependency,
    settings: SettingsDependency,
    uow: UnitOfWorkDependency,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> EvidenceSubmissionResult:
    """Submit once; either idempotency channel replays the original evidence."""
    result = submit_evidence(
        uow,
        user_id=session.user_id,
        evidence=EvidenceCreate(**payload.model_dump(exclude={"client_op_id", "device_id"})),
        recorded_at=runtime.clock.now(),
        timezone=settings.illumination_timezone,
        day_cutoff=time.fromisoformat(settings.illumination_day_cutoff),
        idempotency_key=idempotency_key,
        client_op_id=payload.client_op_id,
        device_id=payload.device_id,
    )
    response.status_code = (
        status.HTTP_200_OK if result.already_recorded else status.HTTP_201_CREATED
    )
    return result


@router.get("/goals/{goal_id}/evidence/confirmed-count", response_model=ConfirmedCountResponse)
def confirmed_count(
    goal_id: uuid.UUID, session: SessionDependency, uow: UnitOfWorkDependency
) -> ConfirmedCountResponse:
    if uow.goals.get_owned(session.user_id, str(goal_id)) is None:
        raise GoalNotFoundError(f"goal {goal_id} 不存在")
    return ConfirmedCountResponse(
        goal_id=str(goal_id), confirmed_count=count_confirmed(uow, goal_id=str(goal_id))
    )


@router.post("/sync/offline", response_model=OfflineSyncResult)
def sync(
    payload: OfflineSyncRequest,
    session: CSRFSessionDependency,
    runtime: RuntimeDependency,
    settings: SettingsDependency,
    uow: UnitOfWorkDependency,
) -> OfflineSyncResult:
    """Adjudicate each queued operation; rejected items never overwrite state."""
    return sync_offline(
        uow,
        user_id=session.user_id,
        operations=payload.operations,
        received_at=runtime.clock.now(),
        timezone=settings.illumination_timezone,
        day_cutoff=time.fromisoformat(settings.illumination_day_cutoff),
        skew_strategy=settings.illumination_clock_skew_strategy,
        skew_limit_minutes=settings.illumination_clock_skew_limit_minutes,
    )
