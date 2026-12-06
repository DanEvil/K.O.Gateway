"""Stage 5: согласие с офертой и режим эксперта.

Revision ID: 0007_terms_expert_mode
Revises: 0006_stage2_security_models

Только guarded ADD COLUMN: существующие подписки, сроки и устройства
не затрагиваются.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0007_terms_expert_mode"
down_revision = "0006_stage2_security_models"
branch_labels = None
depends_on = None


CUSTOMER_COLUMNS: tuple[tuple[str, sa.types.TypeEngine, str | None], ...] = (
    ("agreed_to_terms_at", sa.Integer(), "0"),
    ("expert_mode", sa.Integer(), "0"),
)


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("customers"):
        return
    existing = {column["name"] for column in inspector.get_columns("customers")}
    for name, column_type, default in CUSTOMER_COLUMNS:
        if name in existing:
            continue
        op.add_column(
            "customers",
            sa.Column(name, column_type, nullable=False, server_default=default),
        )


def downgrade() -> None:
    # Данные не трогаем: колонки остаются на месте.
    pass
