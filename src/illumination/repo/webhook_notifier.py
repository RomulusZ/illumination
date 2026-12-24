"""Webhook 通知投递适配器。"""

from __future__ import annotations

import logging

import httpx

from illumination.types.execution import NotificationOutbox

logger = logging.getLogger(__name__)


class WebhookNotifier:
    """通过 HTTP webhook 投递通知；未配置 URL 时 deliver 返回 False。"""

    def __init__(self, url: str, *, timeout: float = 10.0) -> None:
        self._url = url
        self._timeout = timeout

    @property
    def configured(self) -> bool:
        return bool(self._url.strip())

    def deliver(self, notification: NotificationOutbox) -> bool:
        if not self.configured:
            logger.info(
                "webhook_notifier_not_configured notification_id=%s", notification.notification_id
            )
            return False
        payload = {
            "notification_id": notification.notification_id,
            "kind": notification.kind,
            "user_id": notification.user_id,
            "channel": notification.channel.value,
            "created_at": notification.created_at.isoformat(),
        }
        try:
            resp = httpx.post(self._url, json=payload, timeout=self._timeout)
            resp.raise_for_status()
            return True
        except httpx.HTTPError as exc:
            logger.warning(
                "webhook_notifier_delivery_failed notification_id=%s error=%s",
                notification.notification_id,
                type(exc).__name__,
            )
            return False
