"""Email + пароль авторизация для веб-сайта.

Добавляет в таблицу customers поля email, password_hash, is_email_verified
для полноценной веб-авторизации без привязки к Telegram.
"""

from __future__ import annotations

from datetime import datetime, timezone

import sqlalchemy as sa
from alembic import op

revision = "0012_email_auth"
down_revision = "0011_call_bridges"
branch_labels = None
depends_on = None


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    # email — уникальный, индексированный, nullable (старые TG-пользователи без email)
    if inspector.has_table("customers"):
        cols = {c["name"] for c in inspector.get_columns("customers")}
        if "email" not in cols:
            # SQLite не умеет ALTER с UNIQUE: колонку добавляем как обычную,
            # уникальность даёт отдельный индекс ниже (на проде уже так).
            op.add_column(
                "customers",
                sa.Column("email", sa.String(length=255), nullable=True),
            )
            op.create_index(
                "idx_customers_email", "customers", ["email"], unique=True
            )
        if "password_hash" not in cols:
            op.add_column(
                "customers",
                sa.Column("password_hash", sa.String(length=255), nullable=True),
            )
        if "is_email_verified" not in cols:
            op.add_column(
                "customers",
                sa.Column(
                    "is_email_verified",
                    sa.Boolean(),
                    nullable=False,
                    server_default=sa.false(),
                ),
            )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if inspector.has_table("customers"):
        cols = {c["name"] for c in inspector.get_columns("customers")}
        if "email" in cols:
            op.drop_index("idx_customers_email", table_name="customers")
            op.drop_column("customers", "email")
        if "password_hash" in cols:
            op.drop_column("customers", "password_hash")
        if "is_email_verified" in cols:
            op.drop_column("customers", "is_email_verified")
