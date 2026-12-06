"""Baseline: фиксирует текущую схему без изменения данных.

Revision ID: 0001_baseline
Revises:
Create Date: 2026-12-05

На существующей БД применяется безопасно: upgrade() ничего не делает,
дальше идут guarded-миграции, которые добавляют только недостающие колонки.
"""

from __future__ import annotations

revision = "0001_baseline"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    # No-op: схема уже создана runtime-инициализацией; фиксируем точку отсчёта.
    pass


def downgrade() -> None:
    pass
