"""Servers transports/relay, customer modes and promocodes (Stage 2).

Безопасно для существующей БД: только ADD COLUMN с default и CREATE TABLE.
Revision ID: 0002_transports_modes
Revises: 20261203_01
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002_transports_modes"
down_revision = "20261203_01"
branch_labels = None
depends_on = None


SERVER_COLUMNS: list[tuple[str, sa.Column]] = [
    ("relay_host", sa.Column("relay_host", sa.Text(), nullable=False, server_default="168.80.1.143")),
    ("relay_port", sa.Column("relay_port", sa.Integer(), nullable=False, server_default="8000")),
    ("bandwidth_percent", sa.Column("bandwidth_percent", sa.Integer(), nullable=False, server_default="0")),
    ("is_vip_only", sa.Column("is_vip_only", sa.Boolean(), nullable=False, server_default=sa.text("false"))),
    ("reality_sni", sa.Column("reality_sni", sa.Text())),
    ("reality_pbk", sa.Column("reality_pbk", sa.Text())),
    ("reality_sid", sa.Column("reality_sid", sa.Text())),
    ("xhttp_path", sa.Column("xhttp_path", sa.Text())),
    ("ws_path", sa.Column("ws_path", sa.Text())),
    ("cdn_host", sa.Column("cdn_host", sa.Text())),
    ("hysteria2_port", sa.Column("hysteria2_port", sa.Integer())),
    ("hysteria2_obfs", sa.Column("hysteria2_obfs", sa.Text())),
    ("warp_enabled", sa.Column("warp_enabled", sa.Boolean(), nullable=False, server_default=sa.text("false"))),
    ("openflux_config", sa.Column("openflux_config", sa.JSON())),
    ("trusttunnel_port", sa.Column("trusttunnel_port", sa.Integer())),
    ("s3_bypass_config", sa.Column("s3_bypass_config", sa.JSON())),
    ("amneziawg_config", sa.Column("amneziawg_config", sa.JSON())),
    ("anytls_port", sa.Column("anytls_port", sa.Integer())),
    ("dnstt_domain", sa.Column("dnstt_domain", sa.Text())),
    ("dnstt_pubkey", sa.Column("dnstt_pubkey", sa.Text())),
    ("cloud_gateway_host", sa.Column("cloud_gateway_host", sa.Text())),
    ("country_code", sa.Column("country_code", sa.Text())),
    ("latitude", sa.Column("latitude", sa.Float())),
    ("longitude", sa.Column("longitude", sa.Float())),
]

CUSTOMER_COLUMNS: list[tuple[str, sa.Column]] = [
    ("is_vip", sa.Column("is_vip", sa.Boolean(), nullable=False, server_default=sa.text("false"))),
    ("is_paused", sa.Column("is_paused", sa.Boolean(), nullable=False, server_default=sa.text("false"))),
    ("paused_at", sa.Column("paused_at", sa.Integer(), nullable=False, server_default="0")),
    ("last_promise_at", sa.Column("last_promise_at", sa.Integer(), nullable=False, server_default="0")),
    ("custom_direct_domains", sa.Column("custom_direct_domains", sa.JSON(), server_default=sa.text("'[]'"))),
    ("low_data_mode", sa.Column("low_data_mode", sa.Boolean(), nullable=False, server_default=sa.text("false"))),
    ("utm_source", sa.Column("utm_source", sa.Text())),
    ("ref_percent", sa.Column("ref_percent", sa.Integer(), nullable=False, server_default="0")),
    ("yookassa_payment_method_id", sa.Column("yookassa_payment_method_id", sa.Text())),
]


def _existing_columns(table: str) -> set[str]:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(table):
        return set()
    return {column["name"] for column in inspector.get_columns(table)}


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table("servers"):
        server_columns = _existing_columns("servers")
        with op.batch_alter_table("servers") as batch:
            for name, column in SERVER_COLUMNS:
                if name not in server_columns:
                    batch.add_column(column)

    if inspector.has_table("customers"):
        customer_columns = _existing_columns("customers")
        with op.batch_alter_table("customers") as batch:
            for name, column in CUSTOMER_COLUMNS:
                if name not in customer_columns:
                    batch.add_column(column)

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

    if not inspector.has_table("sub_tokens"):
        op.create_table(
            "sub_tokens",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("token", sa.Text(), nullable=False, unique=True),
            sa.Column("label", sa.Text(), nullable=False, server_default=""),
            sa.Column("created_at", sa.Integer(), nullable=False, server_default="0"),
        )
        op.create_index("ix_sub_tokens_user_id", "sub_tokens", ["user_id"])


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table("sub_tokens"):
        op.drop_table("sub_tokens")
    if inspector.has_table("promocodes"):
        op.drop_table("promocodes")
    for table, columns in (("servers", SERVER_COLUMNS), ("customers", CUSTOMER_COLUMNS)):
        existing = _existing_columns(table)
        with op.batch_alter_table(table) as batch:
            for name, _column in reversed(columns):
                if name in existing:
                    batch.drop_column(name)
