"""Напоминания: подписка (24 часа / 2 часа) и аренда нод (5 дней / 24 часа)."""

from __future__ import annotations

import html
import json
import logging
import time
from datetime import datetime, timezone

from app.core import config

log = logging.getLogger(__name__)

WEEK_SECONDS = 7 * 24 * 60 * 60
DAYS_IN_MONTH = 30

WINDOWS = [
    ("24h", 24 * 60 * 60, "24 часа"),
    ("2h", 2 * 60 * 60, "2 часа"),
]

RENT_WINDOW_5D = 5 * 24 * 60 * 60
RENT_WINDOW_1D = 24 * 60 * 60


def _parse_paid_until(value) -> datetime | None:
    """Привести paid_until из SQLite/Postgres к naive UTC."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, (int, float)):
        parsed = datetime.fromtimestamp(float(value), tz=timezone.utc)
    else:
        text = str(value).strip().replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            parsed = None
            for fmt in ("%d.%m.%Y", "%Y/%m/%d"):
                try:
                    parsed = datetime.strptime(text, fmt)
                    break
                except ValueError:
                    continue
            if parsed is None:
                return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


async def notify_rent(notifier, redis, *, now: int | None = None) -> int:
    """Алерты админам об оплате VPS: за 5 дней и за 24 часа (и о просрочке)."""
    from app.db.database import admin_ids_all, list_server_rents, mark_server_rent_notified

    now = int(now if now is not None else time.time())
    admins = sorted(admin_ids_all())
    if not admins:
        log.warning("rent: ADMIN_IDS пуст — напоминания об аренде некому отправлять")
        return 0

    now_dt = datetime.fromtimestamp(now, tz=timezone.utc).replace(tzinfo=None)
    sent = 0
    for server in await list_server_rents():
        paid_until = _parse_paid_until(server.get("paid_until"))
        if paid_until is None:
            continue
        seconds_left = (paid_until - now_dt).total_seconds()
        if seconds_left <= 0:
            key, label, flag, overdue = "1d", "просрочена", "rent_notified_1d", True
        elif seconds_left <= RENT_WINDOW_1D:
            key, label, flag, overdue = "1d", "через 24 часа", "rent_notified_1d", False
        elif seconds_left <= RENT_WINDOW_5D:
            key, label, flag, overdue = "5d", "через 5 дней", "rent_notified_5d", False
        else:
            continue

        if int(server.get(flag) or 0):
            continue
        dedupe = f"rent:{key}:{server['id']}"
        try:
            if redis is not None and await redis.get(dedupe):
                continue
        except Exception:
            pass

        name = server.get("name") or f"#{server['id']}"
        date_text = paid_until.strftime("%d.%m.%Y")
        cost = float(server.get("monthly_cost_rub") or 0)
        if overdue:
            headline = f"🚨 Аренда ноды «{name}» просрочена — оплачена до {date_text}."
        else:
            headline = f"🏠 Аренда ноды «{name}» заканчивается {label} — {date_text}."
        text = headline
        if cost > 0:
            text += f"\nСтоимость: {cost:.0f} ₽/мес."
        text += "\nПродлите VPS и обновите paid_until в админке."

        delivered = False
        for admin_id in admins:
            if await notifier.send_message(text, chat_id=admin_id):
                delivered = True
                sent += 1

        if not delivered:
            continue
        await mark_server_rent_notified(server["id"], flag)
        if flag == "rent_notified_1d":
            # Окно 5 дней могли пропустить (нода добавилась позже) — закрываем оба флага.
            await mark_server_rent_notified(server["id"], "rent_notified_5d")
        if redis is not None:
            try:
                ttl = max(60, int(seconds_left) + 3600) if seconds_left > 0 else 24 * 60 * 60
                await redis.setex(dedupe, ttl, "1")
            except Exception:
                pass

    if sent:
        log.info("rent: отправлено напоминаний об аренде: %s", sent)
    return sent


async def _notify_subscriptions(notifier, redis, *, now: int) -> int:
    from app.db.database import conn

    sent = 0
    for key, seconds, label in WINDOWS:
        async with conn() as db:
            rows = await (await db.execute(
                "SELECT telegram_id, expires_at FROM customers "
                "WHERE expires_at > ? AND expires_at <= ? AND wdtt_password IS NOT NULL "
                "AND wdtt_password != ''",
                (now, now + seconds),
            )).fetchall()
        for row in rows:
            telegram_id = int(row["telegram_id"])
            dedupe = f"notify:{key}:{telegram_id}"
            try:
                if redis is not None and await redis.get(dedupe):
                    continue
            except Exception:
                pass
            site = (config.SITE_URL or "").rstrip("/")
            pay_link = f"{site}/plans?method=sbp" if site else "Mini App → Тарифы → СБП"
            text = (
                f"⏳ Подписка закончится через {label}.\n"
                f"Продлить: {pay_link}"
            )
            delivered = await notifier.send_message(text, chat_id=telegram_id)
            if delivered:
                sent += 1
                if redis is not None:
                    try:
                        await redis.setex(dedupe, max(60, int(row["expires_at"]) - now + 3600), "1")
                    except Exception:
                        pass
    return sent


async def notify_expiring(notifier, redis, *, now: int | None = None) -> int:
    """Единый проход: подписки + аренда нод."""
    now = int(now if now is not None else time.time())
    sent = await _notify_subscriptions(notifier, redis, now=now)
    sent += await notify_rent(notifier, redis, now=now)
    log.info("expiry: отправлено напоминаний: %s", sent)
    return sent


async def notify_expiring_job(notifier, redis) -> int:
    return await notify_expiring(notifier, redis)


# ---------- weekly admin report ----------

def _rub(value: float) -> str:
    return f"{float(value or 0):,.0f}".replace(",", " ") + " ₽"


async def _weekly_rent_rub() -> float:
    """Недельная доля аренды VPS: месячная стоимость * 7/30."""
    from app.db.database import conn

    async with conn() as db:
        row = await (await db.execute(
            "SELECT COALESCE(SUM(monthly_cost_rub), 0) AS total FROM servers"
        )).fetchone()
    monthly = float((row["total"] if row else 0) or 0)
    return monthly * WEEK_SECONDS / (DAYS_IN_MONTH * 24 * 60 * 60)


async def _server_status_summary(redis) -> dict:
    """Последняя сводка health-checker из Redis (system:status)."""
    if redis is None:
        return {}
    try:
        raw = await redis.get("system:status")
    except Exception as exc:
        log.debug("weekly: status из Redis недоступен: %s", exc)
        return {}
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


async def collect_weekly_stats(*, now: int | None = None, redis=None) -> dict:
    """Статистика за 7 дней: деньги, регистрации, триалы, статус серверов."""
    from app.db.database import conn

    now = int(now if now is not None else time.time())
    since = now - WEEK_SECONDS

    async with conn() as db:
        revenue_row = await (await db.execute(
            "SELECT COALESCE(SUM(CAST(amount AS REAL)), 0) AS total FROM payments "
            "WHERE status IN ('paid', 'fulfilled') "
            "AND COALESCE(paid_at, created_at) >= ? AND COALESCE(paid_at, created_at) < ?",
            (since, now + 1),
        )).fetchone()
        customers_row = await (await db.execute(
            "SELECT COUNT(*) AS c FROM customers WHERE created_at >= ? AND created_at < ?",
            (since, now + 1),
        )).fetchone()
        site_row = await (await db.execute(
            "SELECT COUNT(*) AS c FROM site_users WHERE created_at >= ? AND created_at < ?",
            (since, now + 1),
        )).fetchone()
        trials_row = await (await db.execute(
            "SELECT COUNT(*) AS c FROM trials WHERE used_at >= ? AND used_at < ?",
            (since, now + 1),
        )).fetchone()
        converted_row = await (await db.execute(
            "SELECT COUNT(DISTINCT t.telegram_id) AS c FROM trials t "
            "JOIN payments p ON p.telegram_id = t.telegram_id "
            "WHERE t.used_at >= ? AND t.used_at < ? "
            "AND p.status IN ('paid', 'fulfilled') "
            "AND COALESCE(p.paid_at, p.created_at) >= t.used_at",
            (since, now + 1),
        )).fetchone()

    revenue = float((revenue_row["total"] if revenue_row else 0) or 0)
    rent = await _weekly_rent_rub()
    trials = int((trials_row["c"] if trials_row else 0) or 0)
    converted = int((converted_row["c"] if converted_row else 0) or 0)
    return {
        "window_start": since,
        "window_end": now,
        "revenue_rub": revenue,
        "rent_rub": rent,
        "profit_rub": revenue - rent,
        "new_customers": int((customers_row["c"] if customers_row else 0) or 0),
        "new_site_users": int((site_row["c"] if site_row else 0) or 0),
        "trials": trials,
        "trial_converted": converted,
        "trial_conversion": (converted / trials * 100.0) if trials else 0.0,
        "servers": await _server_status_summary(redis),
    }


def _format_weekly_report(stats: dict) -> str:
    start = datetime.fromtimestamp(stats["window_start"], tz=timezone.utc)
    end = datetime.fromtimestamp(stats["window_end"], tz=timezone.utc)
    servers = stats.get("servers") or {}
    if servers:
        overall = str(servers.get("overall") or "unknown")
        nodes = len(servers.get("nodes") or [])
        down = int(servers.get("down") or 0)
        degraded = int(servers.get("degraded") or 0)
        down_items = [str(item) for item in (servers.get("down_items") or [])][:5]
        status_line = f"{overall}: узлов {nodes}, down {down}, degraded {degraded}"
        if down_items:
            status_line += " (" + ", ".join(html.escape(item) for item in down_items) + ")"
    else:
        status_line = "нет данных health-checker"

    return "\n".join([
        "📊 <b>Сводка K.O. Gateway за 7 дней</b>",
        f"<i>{start.strftime('%d.%m')} — {end.strftime('%d.%m')}</i>",
        "",
        f"💰 Выручка: <b>{_rub(stats['revenue_rub'])}</b>",
        f"🏗 Аренда нод: {_rub(stats['rent_rub'])}",
        f"✅ Чистая прибыль: <b>{_rub(stats['profit_rub'])}</b>",
        f"🆕 Регистрации: {stats['new_customers']} Telegram, {stats['new_site_users']} сайт",
        f"🎁 Триалы: {stats['trials']} → оплатили {stats['trial_converted']} "
        f"({stats['trial_conversion']:.0f}%)",
        f"🖥 Серверы: {status_line}",
    ])


async def send_weekly_report(notifier, redis=None, *, now: int | None = None) -> int:
    """Собирает недельную сводку и отправляет каждому админу. Возвращает число доставок."""
    from app.db.database import admin_ids_all

    admins = sorted(admin_ids_all())
    if not admins:
        log.warning("weekly: ADMIN_IDS пуст — отчёт отправлять некому")
        return 0
    stats = await collect_weekly_stats(now=now, redis=redis)
    text = _format_weekly_report(stats)
    sent = 0
    for admin_id in admins:
        if await notifier.send_message(text, chat_id=admin_id):
            sent += 1
    log.info("weekly: отчёт отправлен %s админам", sent)
    return sent


async def weekly_report_job(notifier, redis) -> int:
    return await send_weekly_report(notifier, redis)
