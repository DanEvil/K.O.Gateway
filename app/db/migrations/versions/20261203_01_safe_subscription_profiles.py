"""Add subscription tokens and connection profile fields without dropping data.

Revision ID: 20261203_01
Revises:
"""
from __future__ import annotations

import secrets

import sqlalchemy as sa
from alembic import op

revision = "20261203_01"
down_revision = "0001_baseline"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("customers"):
        op.create_table(
            "customers",
            sa.Column("telegram_id", sa.Integer(), primary_key=True),
            sa.Column("username", sa.Text()),
            sa.Column("wdtt_password", sa.Text()),
            sa.Column("expires_at", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("plan_id", sa.Text()),
            sa.Column("server_id", sa.Integer()),
            sa.Column("sub_id", sa.Text()),
            sa.Column("sub_token", sa.Text()),
            sa.Column("vless_profile", sa.Text()),
            sa.Column("openflux_profile", sa.Text()),
            sa.Column("auto_renew", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("notify_hours", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("payment_method_id", sa.Text()),
            sa.Column("renew_notified", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("renew_charge_exp", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("renew_charge_at", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("renew_charge_payment_id", sa.Text()),
            sa.Column("reminder_sent", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("traffic_notified", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("notify_tg_id", sa.Integer()),
            sa.Column("email", sa.Text()),
            sa.Column("vk_hash_initialized", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("vk_hash_created_at", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("vless_uuid", sa.Text()),
            sa.Column("created_at", sa.Integer(), nullable=False, server_default="0"),
        )
        inspector = sa.inspect(bind)

    existing_columns = {column["name"] for column in inspector.get_columns("customers")}
    for column_name in ("sub_token", "vless_profile", "openflux_profile"):
        if column_name not in existing_columns:
            op.add_column("customers", sa.Column(column_name, sa.Text(), nullable=True))

    rows = bind.execute(
        sa.text("SELECT telegram_id FROM customers WHERE sub_token IS NULL OR sub_token = ''")
    ).fetchall()
    for row in rows:
        bind.execute(
            sa.text(
                "UPDATE customers SET sub_token = :token "
                "WHERE telegram_id = :telegram_id AND (sub_token IS NULL OR sub_token = '')"
            ),
            {"token": secrets.token_urlsafe(32), "telegram_id": row.telegram_id},
        )

    indexes = {index["name"] for index in sa.inspect(bind).get_indexes("customers")}
    if "idx_customers_sub_token" not in indexes:
        op.create_index("idx_customers_sub_token", "customers", ["sub_token"], unique=True)


def downgrade() -> None:
    # Keep user data and profile fields on downgrade; removal is intentionally non-destructive.
    pass
