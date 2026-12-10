"""Call bridges: WB Stream, Яндекс.Телемост, VK Call.

Добавляет колонки для хранения активных ссылок комнат мостов обхода белых
списков в таблицу servers, а также отдельную таблицу call_bridges для
глобальных ссылок мостов (не привязанных к конкретной ноде).
"""

from __future__ import annotations

from datetime import datetime, timezone

import sqlalchemy as sa
from alembic import op

revision = "0011_call_bridges"
down_revision = "0010_vk_token_pool"
branch_labels = None
depends_on = None


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    # call_bridges — глобальные ссылки мостов обхода белых списков
    if not inspector.has_table("call_bridges"):
        op.create_table(
            "call_bridges",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("provider", sa.Text(), nullable=False, unique=True),
            sa.Column("link", sa.Text(), nullable=False),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("updated_at", sa.Integer(), nullable=False, server_default="0"),
        )
        op.create_index(
            "idx_call_bridges_provider", "call_bridges", ["provider"], unique=True
        )

    # Колонки сервера для хранения ссылок комнат мостов (если мост развёрнут на ноде)
    if inspector.has_table("servers"):
        cols = {c["name"] for c in inspector.get_columns("servers")}
        if "wb_bridge_link" not in cols:
            op.add_column(
                "servers",
                sa.Column("wb_bridge_link", sa.Text(), nullable=True),
            )
        if "telemost_bridge_link" not in cols:
            op.add_column(
                "servers",
                sa.Column("telemost_bridge_link", sa.Text(), nullable=True),
            )
        if "vk_bridge_link" not in cols:
            op.add_column(
                "servers",
                sa.Column("vk_bridge_link", sa.Text(), nullable=True),
            )
        if "wb_bridge_enabled" not in cols:
            op.add_column(
                "servers",
                sa.Column(
                    "wb_bridge_enabled",
                    sa.Boolean(),
                    nullable=False,
                    server_default=sa.true(),
                ),
            )
        if "telemost_bridge_enabled" not in cols:
            op.add_column(
                "servers",
                sa.Column(
                    "telemost_bridge_enabled",
                    sa.Boolean(),
                    nullable=False,
                    server_default=sa.true(),
                ),
            )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if inspector.has_table("servers"):
        cols = {c["name"] for c in inspector.get_columns("servers")}
        for col in (
            "wb_bridge_link",
            "telemost_bridge_link",
            "vk_bridge_link",
            "wb_bridge_enabled",
            "telemost_bridge_enabled",
        ):
            if col in cols:
                op.drop_column("servers", col)

    if inspector.has_table("call_bridges"):
        op.drop_table("call_bridges")
