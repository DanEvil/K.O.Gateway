"""Админ-операции, общие для сайта и мини-аппа: фоновая установка панелей WDTT на новые сервера.

Состояние установок живёт здесь, чтобы и сайт (/admin), и API мини-аппа
(/api/v1/admin/*) видели одни и те же записи.
"""
import asyncio
import logging
import time

log = logging.getLogger("admin")

_installs: dict[int, dict] = {}
_install_seq = 0


async def _run_install(install_id: int, name: str, host: str, ssh_port: int, ssh_user: str, ssh_password: str) -> None:
    """Фоновая установка панели WDTT на новый сервер через SSH."""
    from server_setup import SetupError, deploy_server
    from db import list_vk_accounts

    rec = _installs[install_id]
    try:
        accounts = await list_vk_accounts()
        vk_cookies = accounts[0]["cookies"] if accounts else None
        result = await deploy_server(
            host=host, ssh_port=ssh_port, ssh_user=ssh_user,
            ssh_password=ssh_password, name=name, vk_cookies=vk_cookies,
        )
        rec.update(status="done", detail=(
            f"Сервер #{result['id']} добавлен: {result['base_url']} | "
            f"логин панели: {result['panel_username']} | пароль: {result['panel_password']}"
        ))
        log.info("admin: сервер %s (%s) установлен как #%s", name, host, result["id"])
    except SetupError as e:
        rec.update(status="error", detail=str(e)[:1500])
        log.warning("admin: установка %s (%s) не удалась: %s", name, host, e)
    except Exception as e:
        rec.update(status="error", detail=str(e)[:1500])
        log.exception("admin: установка %s (%s)", name, host)
    finally:
        rec["ssh_password"] = None  # пароль SSH больше не храним


def start_install(name: str, host: str, ssh_port: int, ssh_user: str, ssh_password: str) -> dict:
    """Создаёт запись об установке и запускает её фоном. Возвращает запись."""
    global _install_seq
    _install_seq += 1
    iid = _install_seq
    rec = {
        "id": iid, "name": name, "host": host, "status": "running",
        "detail": "", "started": int(time.time()), "ssh_password": None,
    }
    _installs[iid] = rec
    asyncio.create_task(_run_install(iid, name, host, ssh_port, ssh_user, ssh_password))
    return rec


def list_installs(limit: int = 10) -> list[dict]:
    return sorted(_installs.values(), key=lambda x: x["id"], reverse=True)[:limit]


def any_install_running() -> bool:
    return any(i["status"] == "running" for i in _installs.values())


def public_install(rec: dict) -> dict:
    """Запись без секретов — для API и страниц."""
    return {k: v for k, v in rec.items() if k != "ssh_password"}


# ---------------------------------------------------------------------------
# Пользователи и подписки: общие операции для сайта (/admin) и API
# (/api/v1/admin/*). Все изменения срока синхронизируются с панелью WDTT.
# ---------------------------------------------------------------------------

async def _plan_for(plan_id: str | None) -> dict:
    """Тариф из БД или встроенного справочника (пустой dict, если не найден)."""
    from app.db.database import get_plan
    from plans import ALL_PLANS_BY_ID

    pid = str(plan_id or "month").strip() or "month"
    plan = await get_plan(pid)
    if plan:
        return plan
    return dict(ALL_PLANS_BY_ID.get(pid) or {})


async def list_customers_admin(limit: int = 500) -> list[dict]:
    """Список всех пользователей для админ-панели и API."""
    from app.db.database import get_all_customers

    now = int(time.time())
    rows = await get_all_customers()
    result: list[dict] = []
    for row in rows[: max(1, int(limit))]:
        expires_at = int(row.get("expires_at") or 0)
        paused = bool(row.get("is_paused"))
        result.append({
            "telegram_id": int(row.get("telegram_id") or 0),
            "username": row.get("username") or "",
            "plan_id": row.get("plan_id") or "",
            "expires_at": expires_at,
            "is_paused": paused,
            "paused_at": int(row.get("paused_at") or 0),
            "active": expires_at > now and not paused,
            "has_wdtt": bool((row.get("wdtt_password") or "").strip()),
            "server_id": row.get("server_id"),
            "created_at": int(row.get("created_at") or 0),
        })
    return result


async def _provision_and_sync(customer: dict, expires_at: int, plan: dict) -> dict:
    """Гарантирует аккаунт WDTT и синхронизирует срок/лимиты тарифа."""
    from app.db.database import get_customer
    from app.services.payment_fulfillment import _update_panel
    from app.services.subscription import ensure_customer_profiles

    updated = await ensure_customer_profiles(customer, raise_on_error=True, plan=plan)
    if not (updated.get("wdtt_password") or "").strip():
        fresh = await get_customer(int(updated.get("telegram_id") or 0))
        updated = fresh or updated
    if not (updated.get("wdtt_password") or "").strip():
        raise RuntimeError(
            f"WDTT: не удалось выпустить ключ для tg {updated.get('telegram_id')}"
        )
    await _update_panel(
        updated,
        int(expires_at),
        int(plan.get("max_devices") or 3),
        int(plan.get("traffic_gb") or 0),
    )
    return updated


async def extend_subscription(user_id: int, days: int) -> dict:
    """Продлить подписку на days дней и синхронизировать панель WDTT."""
    from app.db.database import get_customer, update_customer_fields

    uid = int(user_id)
    now = int(time.time())
    customer = await get_customer(uid)
    if not customer:
        raise ValueError(f"Клиент {uid} не найден")
    plan = await _plan_for(customer.get("plan_id"))
    base = max(int(customer.get("expires_at") or 0), now)
    new_expires = base + int(days) * 86400
    await update_customer_fields(
        uid, expires_at=new_expires, is_paused=False, paused_at=0,
    )
    updated = await get_customer(uid) or customer
    await _provision_and_sync(updated, new_expires, plan)
    return {"user_id": uid, "expires_at": new_expires, "days": int(days)}


async def issue_subscription(user_id: int, plan_id: str = "month",
                             days: int | None = None) -> dict:
    """Выдать подписку пользователю (создать клиента и аккаунт WDTT при необходимости)."""
    from app.db.database import get_customer, update_customer_fields, upsert_customer

    plan = await _plan_for(plan_id)
    if not plan:
        raise ValueError("Тариф не найден")
    uid = int(user_id)
    pid = str(plan.get("id") or plan_id or "month")
    term_days = int(days) if days else int(plan.get("days") or 30)
    now = int(time.time())
    customer = await get_customer(uid)
    if not customer:
        from server_select import pick_least_loaded_server_id

        server_id = await pick_least_loaded_server_id()
        await upsert_customer(
            uid, "", 0, pid, int(server_id) if server_id else None,
        )
        customer = await get_customer(uid)
    if not customer:
        raise RuntimeError(f"Клиент {uid} не создан")
    base = max(int(customer.get("expires_at") or 0), now)
    new_expires = base + term_days * 86400
    await update_customer_fields(
        uid,
        expires_at=new_expires,
        plan_id=pid,
        is_paused=False,
        paused_at=0,
    )
    updated = await get_customer(uid) or customer
    updated = await _provision_and_sync(updated, new_expires, plan)
    return {
        "user_id": uid,
        "plan_id": pid,
        "expires_at": new_expires,
        "days": term_days,
        "wdtt_password": updated.get("wdtt_password") or "",
    }


async def sell_subscription(user_id: int, plan_id: str = "month") -> dict:
    """Оформить продажу подписки: выдать доступ и записать оплаченный платёж."""
    import secrets as _secrets

    from app.db.database import add_payment, set_payment_status

    plan = await _plan_for(plan_id)
    if not plan:
        raise ValueError("Тариф не найден")
    uid = int(user_id)
    pid = str(plan.get("id") or plan_id or "month")
    result = await issue_subscription(uid, pid)
    now = int(time.time())
    price = float(plan.get("price") or 0)
    payment_id = f"admin-{uid}-{_secrets.token_hex(8)}"
    await add_payment(uid, "admin", payment_id, pid, f"{price:.2f}")
    await set_payment_status(payment_id, "fulfilled", paid_at=now)
    result.update({
        "payment_id": payment_id,
        "amount": price,
        "status": "fulfilled",
    })
    return result
