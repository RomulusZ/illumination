"""通知投递：成功 sent、失败 failed + 稳定错误码、未配置不虚报送达。"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from illumination.runtime.jobs import deliver_outbox_notifications
from illumination.types.enums import NotificationChannel, NotificationStatus
from illumination.types.execution import NotificationOutbox

NOW = datetime(2026, 11, 16, 4, 0, tzinfo=UTC)


class _FakeOutboxRepository:
    def __init__(self, pending: list[NotificationOutbox]) -> None:
        self._pending = pending
        self._by_id: dict[str, NotificationOutbox] = {n.notification_id: n for n in pending}

    def enqueue(self, notification: NotificationOutbox) -> None:
        self._pending.append(notification)
        self._by_id[notification.notification_id] = notification

    def get(self, notification_id: str) -> NotificationOutbox | None:
        return self._by_id.get(notification_id)

    def mark_sent(self, notification_id: str, *, sent_at: datetime) -> None:
        n = self._by_id[notification_id]
        object.__setattr__(n, "status", NotificationStatus.SENT)
        object.__setattr__(n, "sent_at", sent_at)

    def mark_failed(self, notification_id: str, *, reason_code: str) -> None:
        n = self._by_id[notification_id]
        object.__setattr__(n, "status", NotificationStatus.FAILED)
        object.__setattr__(n, "reason_code", reason_code)

    def mark_skipped(self, notification_id: str, *, reason_code: str) -> None:
        n = self._by_id[notification_id]
        object.__setattr__(n, "status", NotificationStatus.SKIPPED)
        object.__setattr__(n, "reason_code", reason_code)

    def list_pending(self, *, channel: str | None = None) -> list[NotificationOutbox]:
        pending = [n for n in self._pending if n.status is NotificationStatus.PENDING]
        if channel is not None:
            pending = [n for n in pending if n.channel.value == channel]
        return pending

    def list_by_user(self, user_id: str) -> list[NotificationOutbox]:
        return [n for n in self._by_id.values() if n.user_id == user_id]


class _UnitOfWork:
    def __init__(self, notifications: _FakeOutboxRepository) -> None:
        self.notifications = notifications
        self.commits = 0
        self.rollbacks = 0

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1


class _SuccessNotifier:
    def deliver(self, notification: NotificationOutbox) -> bool:
        return True


class _FailureNotifier:
    def deliver(self, notification: NotificationOutbox) -> bool:
        return False


def _make_pending(*, user_id: str = "user-1") -> NotificationOutbox:
    return NotificationOutbox(
        notification_id=str(uuid.uuid4()),
        dedupe_key=f"test:{uuid.uuid4()}",
        user_id=user_id,
        channel=NotificationChannel.WEBHOOK,
        kind="review_pending",
        payload_ref=None,
        status=NotificationStatus.PENDING,
        reason_code=None,
        created_at=NOW,
    )


def test_deliver_success_marks_sent() -> None:
    notif = _make_pending()
    uow = _UnitOfWork(_FakeOutboxRepository([notif]))

    result = deliver_outbox_notifications(uow, _SuccessNotifier(), now=NOW)

    assert result.status == "succeeded"
    assert result.processed == 1
    assert result.affected == 1
    assert notif.status is NotificationStatus.SENT
    assert notif.sent_at == NOW
    assert uow.commits == 1


def test_deliver_failure_marks_failed_with_reason_code() -> None:
    notif = _make_pending()
    uow = _UnitOfWork(_FakeOutboxRepository([notif]))

    result = deliver_outbox_notifications(uow, _FailureNotifier(), now=NOW)

    assert result.status == "succeeded"
    assert result.processed == 1
    assert result.reminders == 1  # failed count in reminders field
    assert notif.status is NotificationStatus.FAILED
    assert notif.reason_code == "delivery_failed"


def test_deliver_mixed_success_and_failure() -> None:
    ok = _make_pending()
    fail = _make_pending()
    uow = _UnitOfWork(_FakeOutboxRepository([ok, fail]))

    # 手动实现混合：第一个成功，第二个失败
    class _MixedNotifier:
        def __init__(self) -> None:
            self.calls = 0

        def deliver(self, notification: NotificationOutbox) -> bool:
            self.calls += 1
            return notification.notification_id == ok.notification_id

    result = deliver_outbox_notifications(uow, _MixedNotifier(), now=NOW)

    assert result.processed == 2
    assert result.affected == 1
    assert result.reminders == 1
    assert ok.status is NotificationStatus.SENT
    assert fail.status is NotificationStatus.FAILED


def test_deliver_no_pending_is_noop() -> None:
    uow = _UnitOfWork(_FakeOutboxRepository([]))

    result = deliver_outbox_notifications(uow, _SuccessNotifier(), now=NOW)

    assert result.status == "succeeded"
    assert result.processed == 0
    assert result.affected == 0
    assert uow.commits == 1
