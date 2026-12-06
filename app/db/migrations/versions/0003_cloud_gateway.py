"""Cloud gateway host for white-list bypass (Stage 5 tuning).

Revision ID: 0003_cloud_gateway
Revises: 0002_transports_modes
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0003_cloud_gateway"
down_revision = "0002_transports_modes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("servers"):
        return
    columns = {column["name"] for column in inspector.get_columns("servers")}
    if "cloud_gateway_host" not in columns:
        with op.batch_alter_table("servers") as batch:
            batch.add_column(sa.Column("cloud_gateway_host", sa.Text()))


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("servers"):
        return
    columns = {column["name"] for column in inspector.get_columns("servers")}
    if "cloud_gateway_host" in columns:
        with op.batch_alter_table("servers") as batch:
            batch.drop_column("cloud_gateway_host")
