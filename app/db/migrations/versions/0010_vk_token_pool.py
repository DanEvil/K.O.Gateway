"""VK token pool: аккаунты с нагрузкой, карантином и ошибками.

Revision ID: 0010_vk_token_pool
Revises: 0009_stage1_scale

Таблица ``vk_tokens`` — единый пул VK-аккаунтов для создания звонков
(vk_hash). Существующие строки ``vk_accounts`` переносятся с сохранением id,
чтобы история ``vk_issued.vk_account_id`` осталась валидной. Cookies
шифруются тем же ключом, что и остальные секреты (Fernet).
"""

from __future__ import annotations

from datetime import datetime, timezone

import sqlalchemy as sa
from alembic import op

revision = "0010_vk_token_pool"
down_revision = "0009_stage1_scale"
branch_labels = None
depends_on = None


def _utc_iso(epoch: int | None = None) -> str:
    moment = (
        datetime.fromtimestamp(int(epoch), tz=timezone.utc)
        if epoch
        else datetime.now(timezone.utc)
    )
    return moment.strftime("%Y-%m-%d %H:%M:%S")


def _encrypt(value: str) -> str:
    """Шифруем секрет, если ключ БД доступен; иначе оставляем как есть.

    DataEncryptor.decrypt возвращает исходную строку для не-Fernet значений,
    поэтому незашифрованные старые cookies продолжают читаться.
    """
    try:
        from app.core.security import DataEncryptor
        from config import DB_ENCRYPTION_KEY

        return DataEncryptor(DB_ENCRYPTION_KEY).encrypt(value) or value
    except Exception:
        return value


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    created = False

    if not inspector.has_table("vk_tokens"):
        op.create_table(
            "vk_tokens",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("label", sa.Text(), nullable=False),
            sa.Column("access_token", sa.Text(), nullable=False),
            sa.Column("auth_kind", sa.Text(), nullable=False, server_default="cookies"),
            sa.Column("assigned_users", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("max_users", sa.Integer(), nullable=False, server_default="12"),
            sa.Column("error_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("cooldown_until", sa.DateTime(), nullable=True),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("last_used_at", sa.DateTime(), nullable=True),
            sa.Column("last_error", sa.Text(), nullable=True),
        )
        created = True

    if created:
        op.create_index("idx_vk_tokens_active", "vk_tokens", ["is_active", "cooldown_until"])
        op.create_index("idx_vk_tokens_load", "vk_tokens", ["assigned_users", "max_users"])

    if not inspector.has_table("vk_accounts"):
        return
    if bind.execute(sa.text("SELECT COUNT(*) FROM vk_tokens")).scalar():
        return

    rows = bind.execute(
        sa.text("SELECT id, label, cookies, active, created_at FROM vk_accounts")
    ).fetchall()
    for row in rows:
        bind.execute(
            sa.text(
                "INSERT INTO vk_tokens "
                "(id, label, access_token, auth_kind, assigned_users, max_users, "
                " error_count, cooldown_until, is_active, created_at) "
                "VALUES (:id, :label, :token, 'cookies', 0, 12, 0, NULL, :active, :created)"
            ),
            {
                "id": int(row.id),
                "label": str(row.label),
                "token": _encrypt(str(row.cookies)),
                "active": bool(row.active),
                "created": _utc_iso(row.created_at),
            },
        )


def downgrade() -> None:
    # Пул не удаляем: секреты и история выдач должны пережить откат.
    pass
