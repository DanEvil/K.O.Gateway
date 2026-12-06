"""Stage 1 scale: индексы под выборки воркеров и админки.

Revision ID: 0009_stage1_scale
Revises: 0008_server_rent

Только CREATE INDEX IF NOT EXISTS (через inspector): данные, сроки и
платежи 50 живых клиентов не меняются.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0009_stage1_scale"
down_revision = "0008_server_rent"
branch_labels = None
depends_on = None


INDEXES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("idx_customers_server", "customers", ("server_id",)),
    ("idx_payments_paid_at", "payments", ("paid_at",)),
    ("idx_fulfillments_status", "fulfillments", ("status",)),
)


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    for name, table, columns in INDEXES:
        if not inspector.has_table(table):
            continue
        existing_columns = {column["name"] for column in inspector.get_columns(table)}
        if any(column not in existing_columns for column in columns):
            # Baseline-схема могла быть без этой колонки — индекс не создаём.
            continue
        existing = {index["name"] for index in inspector.get_indexes(table)}
        if name in existing:
            continue
        op.create_index(name, table, list(columns))


def downgrade() -> None:
    # Индексы производительности не трогают данные; при откате оставляем их.
    pass
