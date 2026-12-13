"""持久化会话：签发读取、过期/撤销拒绝、哈希存储与重启恢复。"""

import hashlib
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from illumination.repo.session_store import InMemorySessionStore
from illumination.repo.sql_session_store import SqlSessionStore
from illumination.types.auth import AuthSession
from tests.fakes import FakeClock

NOW = datetime(2026, 12, 13, 4, 0, tzinfo=UTC)
TOKEN = "test-access-token-" + "a" * 32


def _session() -> AuthSession:
    return AuthSession(
        user_id=str(uuid.uuid4()), display_name="测试用户", csrf_token="csrf-" + "b" * 32
    )


def _store(session: Session, clock: FakeClock) -> SqlSessionStore:
    return SqlSessionStore(session, clock=clock, ttl=timedelta(days=7))


def test_save_and_get_round_trip(session: Session) -> None:
    clock = FakeClock(NOW)
    store = _store(session, clock)
    auth = _session()

    store.save(TOKEN, auth)

    assert store.get(TOKEN) == auth
    assert store.get("unknown-token") is None


def test_session_survives_new_store_and_connection(
    session: Session, schema_database_url: str
) -> None:
    clock = FakeClock(NOW)
    auth = _session()
    _store(session, clock).save(TOKEN, auth)

    # 模拟进程重启：全新 store 实例与全新数据库连接。
    engine = create_engine(schema_database_url)
    with Session(engine) as fresh_connection:
        restarted = _store(fresh_connection, clock)
        assert restarted.get(TOKEN) == auth


def test_expired_and_revoked_tokens_are_rejected(session: Session) -> None:
    clock = FakeClock(NOW)
    store = _store(session, clock)
    store.save(TOKEN, _session())
    store.save("revoked-token", _session())

    store.delete("revoked-token")
    store.delete("never-issued-token")  # 未签发 token 的撤销必须静默忽略。
    clock.advance(timedelta(days=8).total_seconds())

    assert store.get("revoked-token") is None
    assert store.get(TOKEN) is None


def test_only_token_hash_is_persisted(session: Session) -> None:
    store = _store(session, FakeClock(NOW))
    store.save(TOKEN, _session())

    row = session.execute(
        text("SELECT token_hash, user_id FROM sessions WHERE token_hash = :digest"),
        {"digest": hashlib.sha256(TOKEN.encode()).hexdigest()},
    ).one()

    assert row.token_hash == hashlib.sha256(TOKEN.encode()).hexdigest()
    assert TOKEN not in row.token_hash
    columns = session.execute(
        text("SELECT column_name FROM information_schema.columns WHERE table_name = 'sessions'")
    ).scalars()
    assert "access_token" not in set(columns)
    assert "token" not in set(columns)


def test_sql_and_memory_stores_share_behavior(session: Session) -> None:
    auth = _session()
    stores = [InMemorySessionStore(), _store(session, FakeClock(NOW))]

    for store in stores:
        store.save(TOKEN, auth)
        assert store.get(TOKEN) == auth
        store.delete(TOKEN)
        assert store.get(TOKEN) is None
        store.delete(TOKEN)  # 重复撤销不报错。
