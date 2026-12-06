"""Web Push subscriptions for emergency config delivery.

Revision ID: 0005_push_subscriptions
Revises: 0004_geo_balance
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0005_push_subscriptions"
down_revision = "0004_geo_balance"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table("push_subscriptions"):
        return
    op.create_table(
        "push_subscriptions",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("endpoint", sa.Text(), nullable=False, unique=True),
        sa.Column("p256dh", sa.Text(), nullable=False),
        sa.Column("auth", sa.Text(), nullable=False),
        sa.Column("created_at", sa.Integer(), nullable=False),
    )
    op.create_index("idx_push_user", "push_subscriptions", ["user_id"])


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("push_subscriptions"):
        return
    op.drop_index("idx_push_user", table_name="push_subscriptions")
    op.drop_table("push_subscriptions")
