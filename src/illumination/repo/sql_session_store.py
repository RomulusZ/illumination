"""PostgreSQL-backed session store: hashed tokens, expiry and soft revocation."""

import hashlib
from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import timedelta

from sqlalchemy.orm import Session

from illumination.repo.models import SessionRow
from illumination.types.auth import AuthSession
from illumination.types.ports import ClockPort

DEFAULT_SESSION_TTL = timedelta(days=7)
SessionFactory = Callable[[], AbstractContextManager[Session]]


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class SqlSessionStore:
    """与 InMemorySessionStore 同一接口；重启后会话仍可从数据库恢复。"""

    def __init__(
        self, session: Session, *, clock: ClockPort, ttl: timedelta = DEFAULT_SESSION_TTL
    ) -> None:
        self._session = session
        self._clock = clock
        self._ttl = ttl

    def save(self, token: str, session: AuthSession) -> None:
        now = self._clock.now()
        self._session.add(
            SessionRow(
                token_hash=_digest(token),
                user_id=session.user_id,
                display_name=session.display_name,
                csrf_token=session.csrf_token,
                created_at=now,
                expires_at=now + self._ttl,
                revoked_at=None,
            )
        )
        self._session.commit()

    def get(self, token: str) -> AuthSession | None:
        row = self._session.get(SessionRow, _digest(token))
        if row is None or row.revoked_at is not None or row.expires_at <= self._clock.now():
            return None
        return AuthSession(
            user_id=row.user_id, display_name=row.display_name, csrf_token=row.csrf_token
        )

    def delete(self, token: str) -> None:
        row = self._session.get(SessionRow, _digest(token))
        if row is None or row.revoked_at is not None:
            return
        row.revoked_at = self._clock.now()
        self._session.commit()


class SqlSessionStoreFactory:
    """每次操作开启独立数据库会话的 SessionStorePort，供长生命周期 AuthService 使用。"""

    def __init__(
        self,
        session_factory: SessionFactory,
        *,
        clock: ClockPort,
        ttl: timedelta = DEFAULT_SESSION_TTL,
    ) -> None:
        self._session_factory = session_factory
        self._clock = clock
        self._ttl = ttl

    def _store(self, session: Session) -> SqlSessionStore:
        return SqlSessionStore(session, clock=self._clock, ttl=self._ttl)

    def save(self, token: str, session: AuthSession) -> None:
        with self._session_factory() as db_session:
            self._store(db_session).save(token, session)

    def get(self, token: str) -> AuthSession | None:
        with self._session_factory() as db_session:
            return self._store(db_session).get(token)

    def delete(self, token: str) -> None:
        with self._session_factory() as db_session:
            self._store(db_session).delete(token)
