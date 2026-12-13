"""PostgreSQL-backed session store: hashed tokens, expiry and soft revocation."""

import hashlib
from datetime import timedelta

from sqlalchemy.orm import Session

from illumination.repo.models import SessionRow
from illumination.types.auth import AuthSession
from illumination.types.ports import ClockPort

DEFAULT_SESSION_TTL = timedelta(days=7)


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
