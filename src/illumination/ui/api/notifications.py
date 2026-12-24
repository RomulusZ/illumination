"""Notifications: read-only list for verification."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Annotated

from fastapi import APIRouter, Depends, Request

from illumination.runtime.composition import Runtime
from illumination.service.errors import ConfigurationError
from illumination.types.execution import NotificationOutbox
from illumination.types.ports import UnitOfWorkPort
from illumination.ui.api.auth import SessionDependency

router = APIRouter(prefix="/api/v1", tags=["notifications"])


def get_unit_of_work(request: Request) -> Iterator[UnitOfWorkPort]:
    runtime: Runtime = request.app.state.runtime
    if runtime.uow_factory is None:
        raise ConfigurationError("通知仓储未装配")
    with runtime.uow_factory() as uow:
        yield uow


UnitOfWorkDependency = Annotated[UnitOfWorkPort, Depends(get_unit_of_work)]


@router.get("/notifications", response_model=list[NotificationOutbox])
def list_notifications(
    session: SessionDependency,
    uow: UnitOfWorkDependency,
) -> list[NotificationOutbox]:
    """List all notifications owned by the current user."""
    return uow.notifications.list_by_user(session.user_id)
