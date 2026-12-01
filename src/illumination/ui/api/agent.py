"""Agent intake SSE: start/resync events, exactly one terminal event, no raw bodies.

事件只携带线程指针、终态与摘要；用户原文与模型回述只落 artifact，不进入事件流。
推进轮上限等截断以类型化 error 事件显式可见；断线恢复走 resync，不重放历史事件。
数据库会话在事件生成器内显式关闭，避免流式响应让事务悬置。
"""

import json
import uuid
from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import Field

from illumination.runtime.composition import Runtime
from illumination.runtime.intake_graph import (
    IntakeGraphRequest,
    IntakeGraphResult,
    IntakeGraphStatus,
)
from illumination.service.errors import (
    ConfigurationError,
    ConversationNotFoundError,
    IlluminationError,
)
from illumination.service.readiness import ReadinessAnswers
from illumination.types.base import IlluminationModel
from illumination.types.enums import GoalStatus
from illumination.types.goal import Goal, GoalVersion
from illumination.ui.api.auth import CSRFSessionDependency

router = APIRouter(prefix="/api/v1/agent", tags=["agent"])


class IntakeStartRequest(IlluminationModel):
    """Client-owned intake input; user identity and thread ownership stay server-side."""

    user_input: str = Field(min_length=1)
    goal: Goal
    version: GoalVersion
    answers: ReadinessAnswers


def get_runtime(request: Request) -> Runtime:
    return request.app.state.runtime


RuntimeDependency = Annotated[Runtime, Depends(get_runtime)]


def _event(seq: int, name: str, data: dict[str, Any]) -> str:
    payload = json.dumps(data, ensure_ascii=False)
    return f"id: {seq}\nevent: {name}\ndata: {payload}\n\n"


def _terminal(result: IntakeGraphResult) -> str:
    if result.status is IntakeGraphStatus.FAILED:
        return _event(
            1,
            "error",
            {"thread_id": result.thread_id, "code": result.error_code or "agent_run_failed"},
        )
    return _event(1, "done", result.model_dump(mode="json"))


async def _run_events(
    runtime: Runtime,
    *,
    user_id: str,
    display_name: str,
    thread_id: str,
    request: IntakeGraphRequest | None,
) -> AsyncIterator[str]:
    """Run inside an explicit session scope; failures emit error and never done."""
    if runtime.uow_factory is None:
        raise ConfigurationError("对话仓储未装配")
    yield _event(0, "resync" if request is None else "start", {"thread_id": thread_id})
    with runtime.uow_factory() as uow:
        try:
            if request is None:
                result = await runtime.resume_intake(uow=uow, thread_id=thread_id)
            else:
                uow.users.ensure(user_id=user_id, display_name=display_name)
                result = await runtime.run_intake(request=request, uow=uow, thread_id=thread_id)
        except IlluminationError as exc:
            yield _event(1, "error", {"thread_id": thread_id, "code": exc.code})
            return
        except Exception:
            yield _event(1, "error", {"thread_id": thread_id, "code": "internal_error"})
            return
    yield _terminal(result)


def _require_owned_thread(runtime: Runtime, *, user_id: str, thread_id: str) -> None:
    if not thread_id.startswith(f"{user_id}:"):
        raise ConversationNotFoundError("对话线程不存在")
    saved = runtime.intake_checkpointer.get_tuple({"configurable": {"thread_id": thread_id}})
    if saved is None:
        raise ConversationNotFoundError("对话线程不存在")


@router.post("/intake")
async def start_intake(
    payload: IntakeStartRequest,
    session: CSRFSessionDependency,
    runtime: RuntimeDependency,
) -> StreamingResponse:
    thread_id = f"{session.user_id}:{uuid.uuid4()}"
    now = runtime.clock.now()
    goal = payload.goal.model_copy(
        update={
            "current_version": 1,
            "started_at": now if payload.goal.status is GoalStatus.ACTIVE else None,
            "closed_at": None,
            "closure_type": None,
        }
    )
    version = payload.version.model_copy(update={"effective_at": now})
    request = IntakeGraphRequest(
        user_id=session.user_id,
        user_input=payload.user_input,
        goal=goal,
        version=version,
        answers=payload.answers,
    )
    events = _run_events(
        runtime,
        user_id=session.user_id,
        display_name=session.display_name,
        thread_id=thread_id,
        request=request,
    )
    return StreamingResponse(events, media_type="text/event-stream")


@router.post("/intake/{thread_id}/resume")
async def resume_intake(
    thread_id: str,
    session: CSRFSessionDependency,
    runtime: RuntimeDependency,
) -> StreamingResponse:
    _require_owned_thread(runtime, user_id=session.user_id, thread_id=thread_id)
    events = _run_events(
        runtime,
        user_id=session.user_id,
        display_name=session.display_name,
        thread_id=thread_id,
        request=None,
    )
    return StreamingResponse(events, media_type="text/event-stream")
