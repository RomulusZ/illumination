"""persistent intents

Revision ID: 0004_intents
Revises: 0003_sessions
Create Date: 2026-12-19

入口对话产出的意图，持久化后可跨重启读取；按 (intent_id) 主键、user_id 索引归属。
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0004_intents"
down_revision: str | None = "0003_sessions"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "intents",
        sa.Column("intent_id", sa.String(length=36), primary_key=True),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("statement", sa.Text, nullable=False),
        sa.Column("situation", sa.Text, nullable=True),
        sa.Column("intended_start_date", sa.Date, nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index("ix_intents_user_id", "intents", ["user_id"])


def downgrade() -> None:
    op.drop_index("ix_intents_user_id", table_name="intents")
    op.drop_table("intents")
