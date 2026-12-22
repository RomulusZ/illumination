"""notification_outbox

Revision ID: 0005_notification_outbox
Revises: 0004_intents
Create Date: 2026-12-21

待投递通知 outbox；按 dedupe_key 唯一、状态机 pending/sent/failed/skipped。
提醒任务写 outbox，投递器后续消费；enqueue 幂等。
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0005_notification_outbox"
down_revision: str | None = "0004_intents"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "notification_outbox",
        sa.Column("notification_id", sa.String(length=36), primary_key=True),
        sa.Column("dedupe_key", sa.String(length=128), nullable=False, unique=True),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("channel", sa.String(length=32), nullable=False),
        sa.Column("kind", sa.String(length=64), nullable=False),
        sa.Column("payload_ref", sa.String(length=256), nullable=True),
        sa.Column(
            "status",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'pending'"),
        ),
        sa.Column("reason_code", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_notification_outbox_pending",
        "notification_outbox",
        ["status", "channel"],
        postgresql_where=sa.text("status = 'pending'"),
    )
    op.create_index(
        "ix_notification_outbox_user",
        "notification_outbox",
        ["user_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_notification_outbox_pending", table_name="notification_outbox")
    op.drop_index("ix_notification_outbox_user", table_name="notification_outbox")
    op.drop_table("notification_outbox")
