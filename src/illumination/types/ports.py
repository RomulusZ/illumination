"""Ports implemented by infrastructure adapters."""

from __future__ import annotations

from datetime import datetime
from typing import Protocol, runtime_checkable

from illumination.types.auth import AuthSession
from illumination.types.common import ArtifactRef
from illumination.types.enums import GoalRole
from illumination.types.execution import (
    Action,
    Cycle,
    Evidence,
    IdempotencyRecord,
    NotificationOutbox,
    Review,
    SyncOpRecord,
)
from illumination.types.goal import Goal, GoalVersion, Intent
from illumination.types.llm import LLMRequest, LLMResponse


@runtime_checkable
class LLMPort(Protocol):
    """External LLM capability used by services."""

    async def complete(self, request: LLMRequest) -> LLMResponse:
        """Return one normalized completion for the request."""
        ...


@runtime_checkable
class ClockPort(Protocol):
    """Injectable time source; tests must not depend on the wall clock."""

    def now(self) -> datetime:
        """Return the current timezone-aware instant."""
        ...


@runtime_checkable
class ArtifactStorePort(Protocol):
    """Durable artifact sink; graph state only carries pointers."""

    def put(self, *, name: str, content: bytes) -> ArtifactRef:
        """Persist content and return its pointer."""
        ...

    def read(self, artifact_id: str) -> bytes:
        """Load the payload for an artifact pointer."""
        ...


@runtime_checkable
class UserRepositoryPort(Protocol):
    """Authenticated user identity persistence."""

    def ensure(self, *, user_id: str, display_name: str) -> None:
        """Create the user row when the session identity is first used."""
        ...


@runtime_checkable
class GoalRepositoryPort(Protocol):
    """目标身份与 append-only 版本快照的持久化。"""

    def add(self, *, user_id: str, goal: Goal) -> None:
        """写入目标身份；同一用户的主位约束由存储层兜底。"""
        ...

    def get(self, goal_id: str) -> Goal | None:
        """按 id 读取目标；不存在返回 None。"""
        ...

    def get_owned(self, user_id: str, goal_id: str) -> Goal | None:
        """读取属于该用户的目标；跨用户访问返回 None。"""
        ...

    def find_active_primary(self, user_id: str) -> Goal | None:
        """读取该用户当前占主位的目标（planned 或 active）。"""
        ...

    def count_active_by_role(self, user_id: str, role: GoalRole) -> int:
        """统计该用户 planned / active 的指标名额占用。"""
        ...

    def save(self, goal: Goal) -> None:
        """更新目标状态与收口字段；不存在时抛 LookupError。"""
        ...

    def append_version(self, version: GoalVersion) -> None:
        """追加一条版本快照及其指标；历史版本不更新。"""
        ...

    def get_version(self, goal_id: str, version_no: int) -> GoalVersion | None:
        """读取指定版本快照；不存在返回 None。"""
        ...

    def get_version_by_id(self, version_id: str) -> GoalVersion | None:
        """按不可变版本 id 读取快照，避免误用目标当前版本。"""
        ...


@runtime_checkable
class CycleRepositoryPort(Protocol):
    """节奏单元的持久化。"""

    def add(self, cycle: Cycle) -> None:
        """写入一个单元；单 active 由存储层兜底。"""
        ...

    def get(self, cycle_id: str) -> Cycle | None:
        """按 id 读取单元。"""
        ...

    def find_active(self, goal_id: str) -> Cycle | None:
        """读取目标当前 active 的单元；closing 不计入。"""
        ...

    def list_expired_active(self, expired_before: datetime) -> list[Cycle]:
        """按 cycle_id 顺序读取已到期但仍 active 的单元，供周期任务收口。"""
        ...

    def list_closing(self) -> list[Cycle]:
        """按 cycle_id 顺序读取 closing 单元，供 Review 待办与提醒。"""
        ...

    def save(self, cycle: Cycle) -> None:
        """更新已有单元的状态与窗口；不存在时抛 LookupError。"""
        ...


@runtime_checkable
class ActionRepositoryPort(Protocol):
    """单元内动作的持久化。"""

    def add(self, action: Action) -> None:
        """写入一个动作。"""
        ...

    def get(self, action_id: str) -> Action | None:
        """按 id 读取动作。"""
        ...

    def save(self, action: Action) -> None:
        """更新动作状态与完成时间；不存在时抛 LookupError。"""
        ...

    def list_for_cycle(self, cycle_id: str) -> list[Action]:
        """按单元读取动作，供评估生成确定性计数快照。"""
        ...


@runtime_checkable
class EvidenceRepositoryPort(Protocol):
    """证据的持久化；计数只读取 confirmed。"""

    def add(self, evidence: Evidence) -> None:
        """写入一条证据。"""
        ...

    def get(self, evidence_id: str) -> Evidence | None:
        """按 id 读取证据。"""
        ...

    def count_confirmed(self, goal_id: str) -> int:
        """统计该目标已成定值的证据条数。"""
        ...

    def list_for_cycle(self, cycle_id: str) -> list[Evidence]:
        """按单元读取证据；评估在 Service 中过滤 confirmed 与业务窗口。"""
        ...


@runtime_checkable
class ReviewRepositoryPort(Protocol):
    """周期与阶段评估的持久化。"""

    def add(self, review: Review) -> None:
        """写入一条评估。"""
        ...

    def get_by_cycle(self, cycle_id: str) -> Review | None:
        """读取某单元的周期评估。"""
        ...


@runtime_checkable
class IdempotencyRepositoryPort(Protocol):
    """在线请求的短 TTL 重放缓存；按用户与 scope 隔离。"""

    def find(self, *, user_id: str, scope: str, key: str) -> IdempotencyRecord | None:
        """命中返回原记录；未命中返回 None。"""
        ...

    def save(
        self,
        *,
        user_id: str,
        scope: str,
        key: str,
        evidence_id: str,
        expires_at: datetime,
    ) -> None:
        """登记一次成功写入，供后续重放。"""
        ...


@runtime_checkable
class SyncOpRepositoryPort(Protocol):
    """离线补传账本；按 (user_id, client_op_id) 去重。"""

    def get(self, *, user_id: str, client_op_id: str) -> SyncOpRecord | None:
        """读取已记录的离线操作。"""
        ...

    def add(self, record: SyncOpRecord) -> None:
        """追加一条离线裁决记录。"""
        ...


@runtime_checkable
class IntentRepositoryPort(Protocol):
    """入口对话意图的持久化；按 user_id 归属隔离。"""

    def add(self, intent: Intent) -> None:
        """写入一个意图。"""
        ...

    def get_owned(self, user_id: str, intent_id: str) -> Intent | None:
        """读取属于该用户的意图；跨用户返回 None。"""
        ...


@runtime_checkable
class NotificationOutboxPort(Protocol):
    """待投递通知 outbox；dedupe_key 唯一，enqueue 已存在时 no-op。"""

    def enqueue(self, notification: NotificationOutbox) -> None:
        """写入一条 pending 通知；同 dedupe_key 已存在时跳过。"""
        ...

    def get(self, notification_id: str) -> NotificationOutbox | None:
        """按 id 读取一条通知。"""
        ...

    def mark_sent(self, notification_id: str, *, sent_at: datetime) -> None:
        """标记为 sent 并写入时间。"""
        ...

    def mark_failed(self, notification_id: str, *, reason_code: str) -> None:
        """标记为 failed 并记录原因。"""
        ...

    def mark_skipped(self, notification_id: str, *, reason_code: str) -> None:
        """标记为 skipped（未配置通道等）并记录原因。"""
        ...

    def list_pending(self, *, channel: str | None = None) -> list[NotificationOutbox]:
        """列出 pending 通知，可选按通道过滤。"""
        ...

    def list_by_user(self, user_id: str) -> list[NotificationOutbox]:
        """列出属于该用户的所有通知（不限状态）。"""
        ...


@runtime_checkable
class SessionStorePort(Protocol):
    """Opaque access-token to server-side session mapping."""

    def save(self, token: str, session: AuthSession) -> None:
        """Store one newly issued session."""
        ...

    def get(self, token: str) -> AuthSession | None:
        """Return None for an unknown or revoked token."""
        ...

    def delete(self, token: str) -> None:
        """Revoke a token; unknown tokens are ignored."""
        ...


@runtime_checkable
class UnitOfWorkPort(Protocol):
    """服务层使用的事务边界；提交或回滚由调用方显式决定。"""

    @property
    def users(self) -> UserRepositoryPort:
        """用户身份仓储。"""
        ...

    @property
    def intents(self) -> IntentRepositoryPort:
        """入口意图仓储。"""
        ...

    @property
    def notifications(self) -> NotificationOutboxPort:
        """通知 outbox 仓储。"""
        ...

    @property
    def goals(self) -> GoalRepositoryPort:
        """目标仓储。"""
        ...

    @property
    def cycles(self) -> CycleRepositoryPort:
        """单元仓储。"""
        ...

    @property
    def actions(self) -> ActionRepositoryPort:
        """动作仓储。"""
        ...

    @property
    def evidences(self) -> EvidenceRepositoryPort:
        """证据仓储。"""
        ...

    @property
    def reviews(self) -> ReviewRepositoryPort:
        """评估仓储。"""
        ...

    @property
    def idempotency(self) -> IdempotencyRepositoryPort:
        """在线幂等重放仓储。"""
        ...

    @property
    def sync_ops(self) -> SyncOpRepositoryPort:
        """离线操作账本。"""
        ...

    def commit(self) -> None:
        """提交当前事务。"""
        ...

    def rollback(self) -> None:
        """回滚当前事务，不留半写入。"""
        ...


@runtime_checkable
class NotifierPort(Protocol):
    """通知投递适配器；成功返回 True，失败返回 False 并记录原因。"""

    def deliver(self, notification: NotificationOutbox) -> bool:
        """投递一条通知；失败时不抛异常，返回 False 由调用方标记 failed。"""
        ...
