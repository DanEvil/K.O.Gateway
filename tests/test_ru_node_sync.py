"""Per-user UUIDs for the RU entry/exit nodes and their sync plan."""

import time

import pytest

from app.db import database as db
from app.services import sub_generator as sg

SHARED_BS = "00000000-0000-4000-8000-000000000003"
SHARED_RU = "00000000-0000-4000-8000-000000000002"
TEST_PUBLIC_KEY = "548I0GTHLzkd0NomvWWUKwIHTJPm3BIOi2gPjJRbS2A"

CFG = {
    "VLESS_ENABLED": True,
    "VLESS_SERVER": "vpn.example.test",
    "VLESS_PORT": 443,
    "VLESS_UUID": "00000000-0000-4000-8000-000000000001",
    "VLESS_SECURITY": "reality",
    "VLESS_SNI": "ya.ru",
    "VLESS_FINGERPRINT": "chrome",
    "VLESS_PUBLIC_KEY": TEST_PUBLIC_KEY,
    "VLESS_SHORT_ID": "deadbeef",
    "VLESS_FLOW": "xtls-rprx-vision",
    "VLESS_XHTTP_ENABLED": False,
    "VLESS_PER_USER": False,
    "OPENFLUX_BASE_LINK": "",
    "EXTRA_SINGBOX_OUTBOUNDS": "",
    "SUB_URLTEST_URL": "",
    "BRAND_NAME": "K.O. Gateway",
    "BS_ENTRY_ENABLED": True,
    "BS_ENTRY_HOST": "ru.example.test",
    "BS_ENTRY_PORT": 443,
    "BS_ENTRY_UUID": SHARED_BS,
    "BS_ENTRY_PUBLIC_KEY": TEST_PUBLIC_KEY,
    "BS_ENTRY_SHORT_ID": "cafebabe",
    "BS_ENTRY_SNI": "ya.ru",
    "BS_ENTRY_FLOW": "xtls-rprx-vision",
    "RU_EXIT_ENABLED": True,
    "RU_EXIT_HOST": "ru-exit.example.test",
    "RU_EXIT_PORT": 443,
    "RU_EXIT_UUID": SHARED_RU,
    "RU_EXIT_PUBLIC_KEY": TEST_PUBLIC_KEY,
    "RU_EXIT_SHORT_ID": "deadbeef",
    "RU_EXIT_SNI": "ya.ru",
    "RU_EXIT_FLOW": "xtls-rprx-vision",
}


class _Cfg:
    def __getattr__(self, name):
        return CFG.get(name, "")


def _profile(user: dict) -> dict:
    import json

    return json.loads(
        sg.build_smart_subscription("android", "K.O. Gateway", cfg=_Cfg(), user=user)
    )


def test_two_users_get_distinct_bs_entry_uuids():
    first = "11111111-1111-4111-8111-111111111111"
    second = "22222222-2222-4222-8222-222222222222"
    a = _profile({"telegram_id": 1, "vless_uuid": first})
    b = _profile({"telegram_id": 2, "vless_uuid": second})
    entry_a = next(o for o in a["outbounds"] if o.get("tag") == "0-bs-entry")
    entry_b = next(o for o in b["outbounds"] if o.get("tag") == "0-bs-entry")
    assert entry_a["uuid"] == first
    assert entry_b["uuid"] == second
    assert entry_a["uuid"] != entry_b["uuid"]
    assert entry_a["uuid"] != SHARED_BS


def test_profile_falls_back_to_shared_uuid_without_personal():
    profile = _profile({"telegram_id": 3})
    entry = next(o for o in profile["outbounds"] if o.get("tag") == "0-bs-entry")
    exit_node = next(o for o in profile["outbounds"] if o.get("tag") == "4-ru-exit")
    assert entry["uuid"] == SHARED_BS
    assert exit_node["uuid"] == SHARED_RU


async def test_ensure_personal_uuid_is_stable_and_unique():
    from app.services.ru_node_sync import ensure_personal_uuid

    await db.init_db()
    active = int(time.time()) + 86400
    await db.upsert_customer(990101, "pw-sync-a", active, "month")
    await db.upsert_customer(990102, "pw-sync-b", active, "month")
    first = await ensure_personal_uuid(990101)
    again = await ensure_personal_uuid(990101)
    other = await ensure_personal_uuid(990102)
    assert first and other
    assert first == again
    assert first != other
    customer = await db.get_customer(990101)
    assert customer["vless_uuid"] == first


async def test_expired_and_paused_customers_are_not_desired():
    from app.services.ru_node_sync import active_customers, desired_clients

    await db.init_db()
    now = int(time.time())
    await db.upsert_customer(990201, "pw-on", now + 86400, "month")
    await db.upsert_customer(990202, "pw-off", now - 60, "month")
    await db.upsert_customer(990203, "pw-pause", now + 86400, "month")
    from app.services.ru_node_sync import ensure_personal_uuid

    await ensure_personal_uuid(990201)
    await ensure_personal_uuid(990202)
    await ensure_personal_uuid(990203)
    await db.update_customer_fields(990203, is_paused=True, expires_at=now)

    rows = await active_customers(now)
    ids = {row["telegram_id"] for row in rows}
    assert 990201 in ids
    assert 990202 not in ids
    assert 990203 not in ids
    clients = desired_clients(rows, flow="xtls-rprx-vision")
    assert all(c["email"] == f"tg{row['telegram_id']}" for c, row in zip(clients, rows))
    assert all(c["flow"] == "xtls-rprx-vision" for c in clients)


def test_plan_sync_removes_expired_uuid():
    from app.services.ru_node_sync import plan_sync

    desired = [
        {"id": "11111111-1111-4111-8111-111111111111", "email": "tg1", "flow": "xtls-rprx-vision"},
    ]
    current = [
        {"id": "11111111-1111-4111-8111-111111111111", "email": "tg1", "flow": "xtls-rprx-vision"},
        {"id": "22222222-2222-4222-8222-222222222222", "email": "tg2", "flow": "xtls-rprx-vision"},
        {"id": SHARED_BS, "email": "bs-entry", "flow": "xtls-rprx-vision"},
    ]
    to_add, to_remove = plan_sync(current, desired)
    assert to_add == []
    assert {item["email"] for item in to_remove} == {"tg2", "bs-entry"}


def test_plan_sync_replaces_changed_uuid():
    from app.services.ru_node_sync import plan_sync

    desired = [
        {"id": "33333333-3333-4333-8333-333333333333", "email": "tg7", "flow": "xtls-rprx-vision"},
    ]
    current = [
        {"id": "44444444-4444-4444-8444-444444444444", "email": "tg7", "flow": "xtls-rprx-vision"},
    ]
    to_add, to_remove = plan_sync(current, desired)
    assert [item["id"] for item in to_add] == ["33333333-3333-4333-8333-333333333333"]
    assert [item["email"] for item in to_remove] == ["tg7"]


async def test_sync_uses_ssh_api_and_persists_clients(monkeypatch):
    from app.services import ru_node_sync as rns

    await db.init_db()
    now = int(time.time())
    await db.upsert_customer(990301, "pw-live", now + 86400, "month")
    uuid_live = await rns.ensure_personal_uuid(990301)
    await db.update_customer_fields(990301, expires_at=now + 86400)

    target = rns.SyncTarget(
        name="bs-entry",
        ssh_host="ru.example.test",
        ssh_port=22,
        ssh_user="root",
        ssh_password="pw",
        xray_bin="/usr/local/bin/xray",
        api_server="127.0.0.1:10085",
        inbound_tag="bs-in",
        inbound_port=10443,
        clients_file="/etc/xray-bs/clients.json",
        flow="xtls-rprx-vision",
    )
    calls: list[str] = []
    stored: dict[str, str] = {}

    async def fake_ssh(target, command: str, timeout: int = 30):
        calls.append(command)
        if command.startswith("cat "):
            return 1, "", "missing"
        if "adu" in command:
            return 0, "Added 1 user(s)", ""
        if "rmu" in command:
            return 0, "Removed 1 user(s)", ""
        if "base64 -d >" in command:
            stored["command"] = command
            return 0, "OK", ""
        return 0, "", ""

    async def fake_active(now_value=None):
        return [
            {"telegram_id": 990302, "vless_uuid": "55555555-5555-4555-8555-555555555555"},
        ]

    async def fake_legacy_emails(_target):
        return ["tg990399", "bs-entry"]

    monkeypatch.setattr(rns, "_ssh", fake_ssh)
    monkeypatch.setattr(rns, "active_customers", fake_active)
    monkeypatch.setattr(rns, "_api_emails", fake_legacy_emails)

    result = await rns.sync_target(target)

    assert result["added"] == 1
    assert result["removed"] == 2
    assert any("adu" in command for command in calls)
    assert any("rmu" in command and "tg990399" in command for command in calls)
    assert any("rmu" in command and "bs-entry" in command for command in calls)
    assert "base64 -d > /etc/xray-bs/clients.json" in stored.get("command", "")


async def test_sync_restores_users_after_node_reboot(monkeypatch):
    import json

    from app.services import ru_node_sync as rns

    target = rns.SyncTarget(
        name="ru-exit",
        ssh_host="ru.example.test",
        ssh_port=22,
        ssh_user="root",
        ssh_password="pw",
        xray_bin="/usr/local/bin/xray",
        api_server="127.0.0.1:10086",
        inbound_tag="ru-in",
        inbound_port=443,
        clients_file="/etc/xray-ru/clients.json",
        flow="xtls-rprx-vision",
    )
    live_uuid = "66666666-6666-4666-8666-666666666666"
    calls: list[str] = []

    async def fake_ssh(_target, command: str, timeout: int = 30):
        calls.append(command)
        if command.startswith("cat "):
            payload = json.dumps([{"id": live_uuid, "email": "tg990401"}])
            return 0, payload, ""
        if "inbounduser" in command:
            # Rebooted daemon: bootstrap config only, personal user gone.
            return 0, json.dumps({"users": [{"email": "ru-exit"}]}), ""
        if "adu" in command:
            return 0, "Added 1 user(s)", ""
        if "rmu" in command:
            return 0, "Removed 1 user(s)", ""
        return 0, "OK", ""

    async def fake_active(now_value=None):
        return [{"telegram_id": 990401, "vless_uuid": live_uuid}]

    monkeypatch.setattr(rns, "_ssh", fake_ssh)
    monkeypatch.setattr(rns, "active_customers", fake_active)

    result = await rns.sync_target(target)

    assert result["added"] == 1
    assert result["removed"] == 1
    assert any("adu" in command for command in calls)
    assert any("rmu" in command and "ru-exit" in command for command in calls)
