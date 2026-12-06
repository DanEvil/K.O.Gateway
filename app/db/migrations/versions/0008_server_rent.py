"""Аренда VPS: paid_until, monthly_cost_rub и флаги напоминаний.

Revision ID: 0008_server_rent
Revises: 0007_terms_expert_mode

Только guarded ADD COLUMN / CREATE INDEX: подписки, сроки и платежи
50 живых клиентов не затрагиваются.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0008_server_rent"
down_revision = "0007_terms_expert_mode"
branch_labels = None
depends_on = None


SERVER_COLUMNS: tuple[tuple[str, sa.types.TypeEngine, str | None], ...] = (
    ("paid_until", sa.DateTime(), None),
    ("monthly_cost_rub", sa.Float(), "0"),
    ("rent_notified_5d", sa.Integer(), "0"),
    ("rent_notified_1d", sa.Integer(), "0"),
)


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("servers"):
        return
    existing = {column["name"] for column in inspector.get_columns("servers")}
    for name, column_type, default in SERVER_COLUMNS:
        if name in existing:
            continue
        op.add_column(
            "servers",
            sa.Column(name, column_type, nullable=default is None, server_default=default),
        )

    indexes = {index["name"] for index in sa.inspect(op.get_bind()).get_indexes("servers")}
    if "ix_servers_paid_until" not in indexes:
        op.create_index("ix_servers_paid_until", "servers", ["paid_until"])


def downgrade() -> None:
    # Данные об аренде не удаляем: колонки остаются.
    pass
