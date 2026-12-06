"""Geo-balancing fields for servers: country_code, latitude, longitude.

Revision ID: 0004_geo_balance
Revises: 0003_cloud_gateway
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0004_geo_balance"
down_revision = "0003_cloud_gateway"
branch_labels = None
depends_on = None

COLUMNS = (
    ("country_code", sa.Text()),
    ("latitude", sa.Float()),
    ("longitude", sa.Float()),
)


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("servers"):
        return
    existing = {column["name"] for column in inspector.get_columns("servers")}
    with op.batch_alter_table("servers") as batch:
        for name, column_type in COLUMNS:
            if name not in existing:
                batch.add_column(sa.Column(name, column_type))


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("servers"):
        return
    existing = {column["name"] for column in inspector.get_columns("servers")}
    with op.batch_alter_table("servers") as batch:
        for name, _column_type in reversed(COLUMNS):
            if name in existing:
                batch.drop_column(name)
