"""幂等周期任务：到期收口、Review 待办与提醒。

job_run_id 由任务名与小时窗口推导；同窗口重复执行不写新副作用：
到期单元只迁移一次，待办/提醒产物按内容寻址落 artifact。
APScheduler 只负责注册与触发，判定全部在可单测的函数里。
"""

import json
import logging
import uuid
from collections.abc import Callable
from datetime import datetime, time
from typing import Any

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from illumination.config.settings import Settings
from illumination.runtime.composition import Runtime
from illumination.service.errors import ConfigurationError, IlluminationError
from illumination.service.review_service import start_closing
from illumination.types.base import IlluminationModel
from illumination.types.common import ArtifactRef
from illumination.types.enums import NotificationChannel, NotificationStatus
from illumination.types.execution import Cycle, NotificationOutbox
from illumination.types.ports import ArtifactStorePort, NotifierPort, UnitOfWorkPort

logger = logging.getLogger(__name__)

CYCLE_EXPIRY_JOB = "cycle_expiry"
REVIEW_TODOS_JOB = "review_todos"
REMINDERS_JOB = "reminders"


class JobRunResult(IlluminationModel):
    """一次任务执行记录；失败也有稳定 status/error_code，不伪装成功。"""

    job_run_id: str
    job_name: str
    window_key: str
    status: str = "succeeded"
    processed: int = 0
    affected: int = 0
    reminders: int = 0
    truncated: bool = False
    error_code: str | None = None
    output_ref: ArtifactRef | None = None


def _window(now: datetime) -> str:
    return now.strftime("%Y%m%dT%H")


def _result(job_name: str, now: datetime, **updates: Any) -> JobRunResult:
    window = _window(now)
    return JobRunResult(
        job_run_id=f"{job_name}:{window}", job_name=job_name, window_key=window, **updates
    )


def _failure(job_name: str, now: datetime, exc: Exception) -> JobRunResult:
    code = exc.code if isinstance(exc, IlluminationError) else "job_execution_failed"
    return _result(job_name, now, status="failed", error_code=code)


def _pending_reviews(uow: UnitOfWorkPort) -> list[Cycle]:
    return [
        cycle
        for cycle in uow.cycles.list_closing()
        if uow.reviews.get_by_cycle(cycle.cycle_id) is None
    ]


def run_cycle_expiry(uow: UnitOfWorkPort, *, now: datetime) -> JobRunResult:
    """到期 active → closing；start_closing 逐单元提交并自行回滚，重复执行为空转。"""
    try:
        expired = uow.cycles.list_expired_active(now)
        for cycle in expired:
            start_closing(uow, cycle_id=cycle.cycle_id, closed_at=now)
    except Exception as exc:
        return _failure(CYCLE_EXPIRY_JOB, now, exc)
    return _result(CYCLE_EXPIRY_JOB, now, processed=len(expired), affected=len(expired))


def run_review_todos(
    uow: UnitOfWorkPort, store: ArtifactStorePort, *, now: datetime
) -> JobRunResult:
    """列出 closing 且未评估的单元；同窗口产物内容一致，不新增 artifact。"""
    try:
        closing = uow.cycles.list_closing()
        pending = _pending_reviews(uow)
        content = json.dumps(
            {
                "window": _window(now),
                "todos": [
                    {
                        "cycle_id": cycle.cycle_id,
                        "goal_id": cycle.goal_id,
                        "closing_until": cycle.closing_until.isoformat()
                        if cycle.closing_until
                        else None,
                    }
                    for cycle in pending
                ],
            },
            ensure_ascii=False,
            sort_keys=True,
        ).encode()
        ref = store.put(name=f"review-todos-{_window(now)}.json", content=content)
    except Exception as exc:
        uow.rollback()
        return _failure(REVIEW_TODOS_JOB, now, exc)
    return _result(
        REVIEW_TODOS_JOB, now, processed=len(closing), affected=len(pending), output_ref=ref
    )


def run_reminders(
    uow: UnitOfWorkPort,
    store: ArtifactStorePort,
    *,
    now: datetime,
    daily_limit: int,
    webhook_configured: bool = False,
) -> JobRunResult:
    """为待评估单元生成提醒计划并写入 outbox；超过每日上限只保留前 N 条并显式截断。"""
    try:
        pending = _pending_reviews(uow)
        reminders = [
            {"cycle_id": cycle.cycle_id, "goal_id": cycle.goal_id, "kind": "review_pending"}
            for cycle in pending
        ]
        truncated = len(reminders) > daily_limit
        selected = reminders[:daily_limit]
        content = json.dumps(
            {"window": _window(now), "reminders": selected, "truncated": truncated},
            ensure_ascii=False,
            sort_keys=True,
        ).encode()
        ref = store.put(name=f"reminders-{_window(now)}.json", content=content)

        # 同时写 outbox；dedupe_key 按 cycle_id + 窗口去重。
        for item in selected:
            goal = uow.goals.get(item["goal_id"])
            if goal is None or goal.user_id is None:
                continue
            dedupe_key = f"review_pending:{item['cycle_id']}:{_window(now)}"
            if webhook_configured:
                status = NotificationStatus.PENDING
                reason_code = None
            else:
                status = NotificationStatus.SKIPPED
                reason_code = "channel_not_configured"
            uow.notifications.enqueue(
                NotificationOutbox(
                    notification_id=str(uuid.uuid4()),
                    dedupe_key=dedupe_key,
                    user_id=goal.user_id,
                    channel=NotificationChannel.WEBHOOK,
                    kind="review_pending",
                    payload_ref=None,
                    status=status,
                    reason_code=reason_code,
                    created_at=now,
                )
            )
        uow.commit()
    except Exception as exc:
        uow.rollback()
        return _failure(REMINDERS_JOB, now, exc)
    return _result(
        REMINDERS_JOB,
        now,
        processed=len(reminders),
        reminders=len(selected),
        truncated=truncated,
        output_ref=ref,
    )


def deliver_outbox_notifications(
    uow: UnitOfWorkPort, notifier: NotifierPort, *, now: datetime
) -> JobRunResult:
    """扫描 pending 通知，逐条投递；成功 sent、失败 failed + 稳定错误码。"""
    try:
        pending = uow.notifications.list_pending()
        delivered = 0
        failed = 0
        for notification in pending:
            ok = notifier.deliver(notification)
            if ok:
                uow.notifications.mark_sent(notification.notification_id, sent_at=now)
                delivered += 1
            else:
                uow.notifications.mark_failed(
                    notification.notification_id, reason_code="delivery_failed"
                )
                failed += 1
        uow.commit()
    except Exception as exc:
        uow.rollback()
        return _failure("notification_delivery", now, exc)
    return JobRunResult(
        job_run_id=f"notification_delivery:{_window(now)}",
        job_name="notification_delivery",
        window_key=_window(now),
        status="succeeded",
        processed=len(pending),
        affected=delivered,
        reminders=failed,
        output_ref=None,
    )


def build_scheduler(runtime: Runtime, settings: Settings) -> BackgroundScheduler:
    """只注册任务与依赖，不启动调度循环；失败记录为稳定 JobRunResult 并写日志。"""
    if runtime.uow_factory is None:
        raise ConfigurationError("周期任务仓储未装配")
    factory = runtime.uow_factory
    scheduler = BackgroundScheduler(timezone=settings.illumination_timezone)

    def execute(run: Callable[[], JobRunResult]) -> JobRunResult:
        result = run()
        if result.status == "failed":
            logger.error("周期任务失败 %s：%s", result.job_run_id, result.error_code)
        return result

    def cycle_expiry() -> JobRunResult:
        with factory() as uow:
            return execute(lambda: run_cycle_expiry(uow, now=runtime.clock.now()))

    def review_todos() -> JobRunResult:
        with factory() as uow:
            return execute(lambda: run_review_todos(uow, runtime.store, now=runtime.clock.now()))

    def reminders() -> JobRunResult:
        with factory() as uow:
            return execute(
                lambda: run_reminders(
                    uow,
                    runtime.store,
                    now=runtime.clock.now(),
                    daily_limit=settings.illumination_daily_reminder_limit,
                    webhook_configured=False,
                )
            )

    reminder_at = time.fromisoformat(settings.illumination_reminder_time)
    scheduler.add_job(
        cycle_expiry,
        IntervalTrigger(minutes=15),
        id=CYCLE_EXPIRY_JOB,
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    scheduler.add_job(
        review_todos,
        IntervalTrigger(minutes=30),
        id=REVIEW_TODOS_JOB,
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    scheduler.add_job(
        reminders,
        CronTrigger(
            hour=reminder_at.hour,
            minute=reminder_at.minute,
            timezone=settings.illumination_timezone,
        ),
        id=REMINDERS_JOB,
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    return scheduler
