"""Canonical identity helpers for legacy site users and SPA customers.

Legacy site accounts live in ``site_users`` and buy under ``-site_user_id``
until they link a Telegram account.  SPA email accounts live in ``customers``
under an auto-assigned positive id.  Older adoption code created a second,
orphan ``customers`` row with ``telegram_id = NULL`` for the same email, which
split the paid subscription from the cabinet identity.  These helpers resolve
and heal that split without losing payment or subscription data.
"""

from __future__ import annotations

import secrets
import time

from app.db import database as db

ALIAS_PROVIDER = "customer_alias"

_SUBSCRIPTION_FIELDS = (
    "wdtt_password",
    "expires_at",
    "plan_id",
    "server_id",
    "sub_id",
    "sub_token",
    "vless_profile",
    "openflux_profile",
    "vless_uuid",
    "aivpn_uri",
    "auto_renew",
    "notify_hours",
    "payment_method_id",
    "renew_notified",
    "renew_charge_exp",
    "renew_charge_at",
    "renew_charge_payment_id",
    "expert_mode",
    "low_data_mode",
    "is_vip",
    "custom_direct_domains",
    "reminder_sent",
    "traffic_notified",
    "notify_tg_id",
)


def canonical_customer_id(site_user: dict) -> int:
    """Return the customer id that owns a legacy site account's data."""
    telegram_id = site_user.get("telegram_id")
    if telegram_id:
        return int(telegram_id)
    return -abs(int(site_user["id"]))


def _is_richer_subscription(source: dict, target: dict) -> bool:
    source_expires = int(source.get("expires_at") or 0)
    target_expires = int(target.get("expires_at") or 0)
    if source_expires != target_expires:
        return source_expires > target_expires
    return bool(source.get("wdtt_password")) and not bool(target.get("wdtt_password"))


async def reconcile_legacy_customer(
    site_user: dict,
    *,
    email: str | None = None,
    password_hash: str | None = None,
    source_uid: int | None = None,
) -> int:
    """Merge an orphan customer row into the legacy site account's canonical row.

    Returns the canonical customer id.  The orphan row is kept as an empty
    tombstone and mapped through ``identities(customer_alias)`` so previously
    issued tokens still resolve to the canonical account.
    """
    canonical = canonical_customer_id(site_user)
    now = int(time.time())
    email_norm = (email or "").strip().lower() or None
    source_id = int(source_uid) if source_uid is not None else None

    async with db.conn() as conn:
        target_row = await (
            await conn.execute(
                "SELECT * FROM customers WHERE telegram_id = ?", (canonical,)
            )
        ).fetchone()
        target = dict(target_row) if target_row else None

        source = None
        if source_id is not None and source_id != canonical:
            row = await (
                await conn.execute(
                    "SELECT * FROM customers WHERE telegram_id = ?", (source_id,)
                )
            ).fetchone()
            source = dict(row) if row else None
        if source is None and email_norm:
            row = await (
                await conn.execute(
                    "SELECT * FROM customers WHERE lower(email) = ? "
                    "AND telegram_id != ?",
                    (email_norm, canonical),
                )
            ).fetchone()
            source = dict(row) if row else None
            if source is not None:
                source_id = int(source["telegram_id"])
        if source is None:
            source_id = None

        if email_norm is None and source is not None:
            email_norm = (source.get("email") or "").strip().lower() or None
        if email_norm is None and target is not None:
            email_norm = (target.get("email") or "").strip().lower() or None

        if password_hash is None and source is not None:
            password_hash = source.get("password_hash")
        if password_hash is None and target is not None:
            password_hash = target.get("password_hash")

        source_trial = None
        if source_id is not None:
            source_trial = await (
                await conn.execute(
                    "SELECT used_at FROM trials WHERE telegram_id = ?", (source_id,)
                )
            ).fetchone()

        if target is None:
            if source is not None:
                copy_columns = [
                    name
                    for name in source
                    if name not in {
                        "telegram_id",
                        "email",
                        "password_hash",
                        "is_email_verified",
                    }
                ]
                columns = ["telegram_id", *copy_columns, "email", "password_hash",
                           "is_email_verified"]
                values = [canonical, *(source[name] for name in copy_columns),
                          None, None, 0]
                placeholders = ", ".join("?" for _ in columns)
                await conn.execute(
                    f"INSERT INTO customers ({', '.join(columns)}) "
                    f"VALUES ({placeholders})",
                    values,
                )
            else:
                await conn.execute(
                    "INSERT INTO customers (telegram_id, expires_at, created_at, "
                    "sub_token) VALUES (?, 0, ?, ?)",
                    (canonical, now, secrets.token_urlsafe(24)),
                )
            target_row = await (
                await conn.execute(
                    "SELECT * FROM customers WHERE telegram_id = ?", (canonical,)
                )
            ).fetchone()
            target = dict(target_row) if target_row else {}
        elif source is not None and _is_richer_subscription(source, target):
            available = [name for name in _SUBSCRIPTION_FIELDS if name in source]
            if available:
                assignments = ", ".join(f"{name} = ?" for name in available)
                await conn.execute(
                    f"UPDATE customers SET {assignments} WHERE telegram_id = ?",
                    [source[name] for name in available] + [canonical],
                )

        if source_id is not None and source_id != canonical:
            await conn.execute(
                "UPDATE payments SET telegram_id = ? WHERE telegram_id = ?",
                (canonical, source_id),
            )
            await conn.execute(
                "UPDATE fulfillments SET telegram_id = ? WHERE telegram_id = ?",
                (canonical, source_id),
            )
            if source_trial is not None:
                existing_trial = await (
                    await conn.execute(
                        "SELECT 1 FROM trials WHERE telegram_id = ?", (canonical,)
                    )
                ).fetchone()
                if existing_trial is None:
                    await conn.execute(
                        "UPDATE trials SET telegram_id = ? WHERE telegram_id = ?",
                        (canonical, source_id),
                    )
                else:
                    await conn.execute(
                        "DELETE FROM trials WHERE telegram_id = ?", (source_id,)
                    )
            await conn.execute(
                "UPDATE customers SET email = NULL, password_hash = NULL, "
                "is_email_verified = 0, wdtt_password = NULL, expires_at = 0, "
                "plan_id = NULL, server_id = NULL, sub_id = NULL, sub_token = NULL, "
                "vless_profile = NULL, openflux_profile = NULL, vless_uuid = NULL, "
                "aivpn_uri = NULL, auto_renew = 0, notify_hours = 0, "
                "payment_method_id = NULL, renew_notified = 0, renew_charge_exp = 0, "
                "renew_charge_at = 0, renew_charge_payment_id = NULL, "
                "reminder_sent = 0, traffic_notified = 0 "
                "WHERE telegram_id = ?",
                (source_id,),
            )
            await conn.execute(
                "INSERT INTO identities (provider, subject, user_id, created_at) "
                "VALUES (?, ?, ?, ?) "
                "ON CONFLICT(provider, subject) DO UPDATE SET "
                "user_id = excluded.user_id",
                (ALIAS_PROVIDER, str(source_id), canonical, now),
            )

        if email_norm or password_hash:
            await conn.execute(
                "UPDATE customers SET email = COALESCE(?, email), "
                "password_hash = COALESCE(?, password_hash), "
                "is_email_verified = CASE WHEN ? IS NOT NULL THEN 1 "
                "ELSE is_email_verified END WHERE telegram_id = ?",
                (email_norm, password_hash, password_hash, canonical),
            )
        if email_norm:
            await conn.execute(
                "INSERT INTO identities (provider, subject, user_id, created_at) "
                "VALUES ('email', ?, ?, ?) "
                "ON CONFLICT(provider, subject) DO UPDATE SET "
                "user_id = excluded.user_id",
                (email_norm, canonical, now),
            )
    return canonical


async def resolve_canonical_uid(uid: int) -> int | None:
    """Resolve a token uid (including an old orphan id) to its canonical row."""
    uid = int(uid)
    async with db.conn() as conn:
        alias = await (
            await conn.execute(
                "SELECT user_id FROM identities WHERE provider = ? AND subject = ?",
                (ALIAS_PROVIDER, str(uid)),
            )
        ).fetchone()
    if alias is not None:
        mapped = int(alias["user_id"])
        if await db.get_customer(mapped) is not None:
            return mapped

    customer = await db.get_customer(uid)
    if not customer:
        return uid
    email = (customer.get("email") or "").strip().lower()
    if not email:
        return uid
    site_user = await db.get_site_user_by_email(email)
    if not site_user:
        return uid
    canonical = canonical_customer_id(site_user)
    if canonical == uid:
        return uid
    return await reconcile_legacy_customer(
        site_user, email=email, source_uid=uid
    )
