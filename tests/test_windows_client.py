"""Windows-клиент: платформа, mixed-in, страницы подключения и загрузка файлов."""

import json
import re
import time
from pathlib import Path

import httpx
import pytest

from app.core import config
from app.db import database as db
from app.main import app
from app.services import sub_generator as sg
from app.web.routes import api_admin

TEST_PUBLIC_KEY = "548I0GTHLzkd0NomvWWUKwIHTJPm3BIOi2gPjJRbS2A"

CFG = {
    "VLESS_ENABLED": True,
    "VLESS_SERVER": "vpn.example.test",
    "VLESS_PORT": 443,
    "VLESS_UUID": "00000000-0000-4000-8000-000000000001",
    "VLESS_SECURITY": "reality",
    "VLESS_SNI": "ya.ru",
    "VLESS_FINGERPRINT": "randomized",
    "VLESS_PUBLIC_KEY": TEST_PUBLIC_KEY,
    "VLESS_SHORT_ID": "deadbeef",
    "VLESS_FLOW": "xtls-rprx-vision",
    "VLESS_XHTTP_ENABLED": False,
    "CDN_HOST": "cdn.example.test",
    "EXTRA_SINGBOX_OUTBOUNDS": "",
    "SUB_URLTEST_URL": "",
    "HYSTERIA2_ENABLED": False,
    "CLOUD_GATEWAY_HOST": "",
}


class _Cfg:
    def __getattr__(self, name):
        return CFG.get(name, "")


@pytest.fixture(autouse=True)
def active_domain(monkeypatch):
    monkeypatch.setattr(config, "get_active_sub_domain", lambda: "sub.example.test")


def _profile(platform: str) -> dict:
    return json.loads(sg.build_smart_subscription(platform, "K.O.", cfg=_Cfg()))


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


# ---------------------------------------------------------------------------
# Платформа и конфиг
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "ua",
    [
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Hiddify/2.5.7 (Windows NT 10.0; Win64; x64)",
        "v2rayN/6.31",
        "Nekoray/3.26",
        "ClashforWindows/0.20.39",
    ],
)
def test_detect_platform_windows(ua):
    assert sg.detect_platform(ua) == "windows"


def test_detect_platform_mobile_unchanged():
    assert sg.detect_platform("Rawline/1.1.8 Android 14") == "android"
    assert sg.detect_platform("Happ/1.9 iPhone Darwin") == "ios"
    assert sg.detect_platform("sing-box 1.10.0") == "ios"


def test_windows_profile_has_mixed_and_tun():
    profile = _profile("windows")
    types = {item["type"]: item for item in profile["inbounds"]}
    assert types["tun"]["auto_route"] is True
    assert types["tun"]["strict_route"] is True
    mixed = types["mixed"]
    assert mixed["listen"] == "127.0.0.1"
    assert mixed["listen_port"] == 2080
    assert mixed["set_system_proxy"] is True


def test_windows_profile_drops_android_package_rules():
    windows_rules = _profile("windows")["route"]["rules"]
    android_rules = _profile("android")["route"]["rules"]
    assert not any("package_name" in rule for rule in windows_rules)
    assert any("package_name" in rule for rule in android_rules)
    assert "mixed" not in {item["type"] for item in _profile("android")["inbounds"]}


# ---------------------------------------------------------------------------
# Страницы
# ---------------------------------------------------------------------------

async def test_connect_page_offers_own_windows_client():
    """На Windows страница подключения отдаёт наш KOGateway.exe, а не Hiddify."""
    from aiohttp.test_utils import make_mocked_request
    from app.web.routes import subscriptions as subscr

    req = make_mocked_request(
        "GET",
        "/connect/tok-WIN_1",
        match_info={"token": "tok-WIN_1"},
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
    )
    resp = await subscr.handle_connect(req)
    assert resp.status == 200
    assert "Скачать K.O. Gateway для Windows (.exe)" in resp.text
    assert "/download/windows/exe" in resp.text
    assert "hiddify://import/" not in resp.text
    assert "Hiddify-Windows-Setup.exe" not in resp.text
    # Ключи подключения с сайта убраны: на странице нет raw-ключа WDTT.
    assert "Скопировать ключ WDTT" not in resp.text


async def test_download_page_windows_block_and_aivpn_spoiler():
    async with _client() as c:
        resp = await c.get("/download")
    assert resp.status_code == 200
    body = resp.text
    # Windows качается нашим установщиком: Hiddify-фолбэк убран.
    assert 'href="/download/windows/exe"' in body
    assert "Hiddify-Windows-Setup.exe" not in body
    assert 'href="/download/apk"' in body
    assert "<details" not in body
    assert "aivpn-windows.zip" not in body


async def test_download_page_shows_no_connection_keys():
    """Страница /download не показывает ключи: подключение только кнопкой."""
    from app.services.aivpn import build_aivpn_uri

    await db.init_db()
    uid = 970201
    token = await db.upsert_customer(uid, "pwd-win", int(time.time()) + 86400, "month")
    key = build_aivpn_uri("1.2.3.4", 8443, "c2VydmVyLXB1YmtleQ", psk="cHNr", client_ip="10.8.0.2")
    async with db.conn() as conn:
        await conn.execute(
            "UPDATE customers SET aivpn_uri = ? WHERE telegram_id = ?",
            (key, uid),
        )
    async with _client() as c:
        resp = await c.get("/download", params={"token": token})
    assert resp.status_code == 200
    assert key not in resp.text


async def test_download_page_renders_no_aivpn_key():
    """Ключ AIVPN тоже не показываем: клиенты подключаются кнопкой."""
    from app.services.aivpn import build_aivpn_uri

    await db.init_db()
    uid = 970203
    token = await db.upsert_customer(uid, "pwd-win3", int(time.time()) + 86400, "month")
    key = build_aivpn_uri("1.2.3.4", 8443, "c2VydmVyLXB1YmtleQ", psk="cHNr", client_ip="10.8.0.2")
    async with db.conn() as conn:
        await conn.execute(
            "UPDATE customers SET aivpn_uri = ? WHERE telegram_id = ?",
            (key, uid),
        )
    async with _client() as c:
        resp = await c.get("/download", params={"token": token})
    assert resp.status_code == 200
    assert key not in resp.text


async def test_download_page_hides_dead_vless_style_aivpn_key():
    """Old stored VLESS-style value is not a working aivpn-client key."""
    await db.init_db()
    uid = 970202
    token = await db.upsert_customer(uid, "pwd-win2", int(time.time()) + 86400, "month")
    async with db.conn() as conn:
        await conn.execute(
            "UPDATE customers SET aivpn_uri = ? WHERE telegram_id = ?",
            ("aivpn://client@1.2.3.4:8443?security=reality#win", uid),
        )
    async with _client() as c:
        resp = await c.get("/download", params={"token": token})
    assert resp.status_code == 200
    assert "aivpn://client@1.2.3.4:8443" not in resp.text


# ---------------------------------------------------------------------------
# Загрузка клиентов из админки
# ---------------------------------------------------------------------------

def _admin_headers() -> dict:
    from app.web.routes.api_v1 import make_session

    admin_id = next(iter(config.ADMIN_IDS))
    return {"Authorization": "Bearer " + make_session(admin_id, config.TELEGRAM_TOKEN)}


async def test_upload_windows_installer(monkeypatch, tmp_path):
    dest = tmp_path / "Hiddify-Windows-Setup.exe"
    monkeypatch.setitem(api_admin.UPLOAD_TARGETS, "windows", (dest, ".exe", 250 * 1024 * 1024))
    async with _client() as c:
        resp = await c.post(
            "/api/v1/admin/upload-apk",
            headers=_admin_headers(),
            data={"target": "windows"},
            files={"file": ("Hiddify-Windows-Setup.exe", b"MZsetup", "application/octet-stream")},
        )
    assert resp.status_code == 200, resp.text
    assert resp.json()["target"] == "windows"
    assert dest.read_bytes() == b"MZsetup"


async def test_upload_kogateway_apk(monkeypatch, tmp_path):
    dest = tmp_path / "KOGateway-arm64-v8a.apk"
    monkeypatch.setitem(api_admin.UPLOAD_TARGETS, "kogateway", (dest, ".apk", 200 * 1024 * 1024))
    async with _client() as c:
        resp = await c.post(
            "/api/v1/admin/upload-apk",
            headers=_admin_headers(),
            data={"target": "kogateway"},
            files={"file": ("KOGateway-arm64-v8a.apk", b"PKapk", "application/vnd.android.package-archive")},
        )
    assert resp.status_code == 200, resp.text
    assert resp.json()["target"] == "kogateway"
    assert dest.read_bytes() == b"PKapk"


async def test_upload_rejects_wrong_extension_and_target(monkeypatch, tmp_path):
    dest = tmp_path / "KOGateway-Windows.zip"
    monkeypatch.setitem(api_admin.UPLOAD_TARGETS, "aivpn", (dest, ".zip", 250 * 1024 * 1024))
    async with _client() as c:
        wrong_ext = await c.post(
            "/api/v1/admin/upload-apk",
            headers=_admin_headers(),
            data={"target": "aivpn"},
            files={"file": ("setup.exe", b"MZ", "application/octet-stream")},
        )
        bad_target = await c.post(
            "/api/v1/admin/upload-apk",
            headers=_admin_headers(),
            data={"target": "linux"},
            files={"file": ("client.zip", b"PK", "application/zip")},
        )
    assert wrong_ext.status_code == 400
    assert bad_target.status_code == 400


# ---------------------------------------------------------------------------
# Сборка Windows-клиента: статическая CRT и согласованность версий
# ---------------------------------------------------------------------------

WINDOWS_CLIENT_DIR = Path(__file__).resolve().parent.parent / "windows_client"


def test_windows_client_statically_links_crt():
    """KOGateway.exe не должен требовать VCRUNTIME140.dll на чистой Windows."""
    cargo_cfg = (WINDOWS_CLIENT_DIR / ".cargo" / "config.toml").read_text(encoding="utf-8")
    build_ps1 = (WINDOWS_CLIENT_DIR / "build.ps1").read_text(encoding="utf-8")
    workflow = (
        WINDOWS_CLIENT_DIR.parent / ".github" / "workflows" / "windows-client.yml"
    ).read_text(encoding="utf-8")

    assert "target-feature=+crt-static" in cargo_cfg
    assert "target-feature=+crt-static" in build_ps1
    assert "VCRUNTIME" in build_ps1
    assert "target-feature=+crt-static" in workflow
    assert "Verify static CRT" in workflow


def test_windows_client_versions_are_in_sync():
    cargo = (WINDOWS_CLIENT_DIR / "Cargo.toml").read_text(encoding="utf-8")
    util = (WINDOWS_CLIENT_DIR / "src" / "util.rs").read_text(encoding="utf-8")
    iss = (WINDOWS_CLIENT_DIR / "installer" / "kogateway.iss").read_text(encoding="utf-8")

    version = re.search(r'^version\s*=\s*"([^"]+)"', cargo, re.M).group(1)
    assert f'APP_VERSION: &str = "{version}"' in util
    assert f'USER_AGENT: &str = "KOGateway/{version} (Windows)"' in util
    assert f'AppVersion "{version}"' in iss

    build = int(re.search(r"APP_BUILD:\s*u32\s*=\s*(\d+)", util).group(1))
    assert build >= 305
