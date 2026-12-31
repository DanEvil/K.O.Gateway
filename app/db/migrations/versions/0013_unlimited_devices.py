"""Профили без учёта количества устройств.

Добавляет customers.unlimited_devices (0/1). Для таких профилей интерфейс
не показывает карточку устройств, а панель WDTT получает высокий max_devices.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0013_unlimited_devices"
down_revision = "0012_email_auth"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("customers"):
        return
    cols = {c["name"] for c in inspector.get_columns("customers")}
    if "unlimited_devices" not in cols:
        op.add_column(
            "customers",
            sa.Column(
                "unlimited_devices",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            ),
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("customers"):
        return
    cols = {c["name"] for c in inspector.get_columns("customers")}
    if "unlimited_devices" in cols:
        op.drop_column("customers", "unlimited_devices")
