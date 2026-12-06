"""Stage 2: AIVPN fields, expert mode, promocodes, family slots, push cascade.

Revision ID: 0006_stage2_security_models
Revises: 0005_push_subscriptions

Миграция не удаляет и не пересоздаёт данные: все операции — guarded
ADD COLUMN / CREATE TABLE IF NOT EXISTS, поэтому 50 живых клиентов и их
expires_at сохраняются как есть.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0006_stage2_security_models"
down_revision = "0005_push_subscriptions"
branch_labels = None
depends_on = None


CUSTOMER_COLUMNS: tuple[tuple[str, sa.types.TypeEngine, str | None], ...] = (
    ("is_vip", sa.Integer(), "0"),
    ("is_paused", sa.Integer(), "0"),
    ("paused_at", sa.Integer(), "0"),
    ("last_promise_at", sa.Integer(), "0"),
    ("custom_direct_domains", sa.Text(), "'[]'"),
    ("low_data_mode", sa.Integer(), "0"),
    ("expert_mode", sa.Integer(), "0"),
    ("aivpn_uri", sa.Text(), None),
    ("utm_source", sa.Text(), None),
    ("ref_percent", sa.Integer(), "0"),
    ("yookassa_payment_method_id", sa.Text(), None),
)

SERVER_COLUMNS: tuple[tuple[str, sa.types.TypeEngine, str | None], ...] = (
    ("relay_host", sa.Text(), "'168.80.1.143'"),
    ("relay_port", sa.Integer(), "8000"),
    ("bandwidth_percent", sa.Integer(), "0"),
    ("is_vip_only", sa.Integer(), "0"),
    ("reality_sni", sa.Text(), None),
    ("reality_pbk", sa.Text(), None),
    ("reality_sid", sa.Text(), None),
    ("xhttp_path", sa.Text(), None),
    ("ws_path", sa.Text(), None),
    ("cdn_host", sa.Text(), None),
    ("hysteria2_port", sa.Integer(), None),
    ("hysteria2_obfs", sa.Text(), None),
    ("warp_enabled", sa.Integer(), "0"),
    ("openflux_config", sa.Text(), None),
    ("trusttunnel_port", sa.Integer(), None),
    ("s3_bypass_config", sa.Text(), None),
    ("amneziawg_config", sa.Text(), None),
    ("anytls_port", sa.Integer(), None),
    ("dnstt_domain", sa.Text(), None),
    ("dnstt_pubkey", sa.Text(), None),
    ("cloud_gateway_host", sa.Text(), None),
    ("country_code", sa.Text(), None),
    ("latitude", sa.Float(), None),
    ("longitude", sa.Float(), None),
    ("aivpn_enabled", sa.Integer(), "0"),
    ("aivpn_port", sa.Integer(), "8443"),
    ("aivpn_relay_port", sa.Integer(), "8001"),
)


def _add_missing(table: str, columns) -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(table):
        return
    existing = {column["name"] for column in inspector.get_columns(table)}
    for name, column_type, default in columns:
        if name in existing:
            continue
        op.add_column(
            table,
            sa.Column(name, column_type, nullable=default is None, server_default=default),
        )


def upgrade() -> None:
    _add_missing("customers", CUSTOMER_COLUMNS)
    _add_missing("servers", SERVER_COLUMNS)

    inspector = sa.inspect(op.get_bind())

    if not inspector.has_table("sub_tokens"):
        op.create_table(
            "sub_tokens",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("token", sa.Text(), nullable=False, unique=True),
            sa.Column("label", sa.Text(), nullable=False, server_default=""),
            sa.Column("created_at", sa.Integer(), nullable=False, server_default="0"),
        )
        op.create_index("idx_sub_tokens_user", "sub_tokens", ["user_id"])

    if not inspector.has_table("promocodes"):
        op.create_table(
            "promocodes",
            sa.Column("code", sa.Text(), primary_key=True),
            sa.Column("discount_percent", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("bonus_days", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("max_uses", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("used_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("expires_at", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("created_at", sa.Integer(), nullable=False, server_default="0"),
        )

    if not inspector.has_table("push_subscriptions"):
        op.create_table(
            "push_subscriptions",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column(
                "user_id",
                sa.Integer(),
                sa.ForeignKey("customers.telegram_id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("endpoint", sa.Text(), nullable=False, unique=True),
            sa.Column("p256dh", sa.Text(), nullable=False),
            sa.Column("auth", sa.Text(), nullable=False),
            sa.Column("created_at", sa.Integer(), nullable=False, server_default="0"),
        )
        op.create_index("idx_push_user", "push_subscriptions", ["user_id"])

    # Индексы воркеров (идемпотентно).
    existing_indexes = {index["name"] for index in sa.inspect(op.get_bind()).get_indexes("customers")}
    if "idx_customers_expires" not in existing_indexes:
        op.create_index("idx_customers_expires", "customers", ["expires_at"])


def downgrade() -> None:
    # Данные клиентов не трогаем: колонки остаются, таблицы остаются.
    pass
