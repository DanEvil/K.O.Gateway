"""Автообновление Android-клиента: контракт /api/v1/client/version."""

import hashlib
import os

import httpx
import pytest

from app.core import config
from app.main import app
from app.web.routes import api_miniapp


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


@pytest.fixture(autouse=True)
def public_base(monkeypatch):
    monkeypatch.setattr(config, "get_active_sub_domain", lambda: "sub.example.test")


@pytest.fixture
def apk(tmp_path, monkeypatch):
    path = tmp_path / "KOGateway-arm64-v8a.apk"
    path.write_bytes(b"PK\x03\x04release-apk" * 1024)
    monkeypatch.setattr(api_miniapp, "CLIENT_APK_PATH", str(path))
    monkeypatch.setattr(api_miniapp, "CLIENT_VERSION_PATH", str(tmp_path / "version.json"))
    monkeypatch.setattr(api_miniapp, "CLIENT_APP_VERSION", "1.0.0")
    monkeypatch.setattr(api_miniapp, "CLIENT_APP_BUILD", 1999)
    monkeypatch.setattr(api_miniapp, "CLIENT_MIN_SUPPORTED_BUILD", 1500)
    api_miniapp._apk_meta_cache.clear()
    api_miniapp._version_cache.clear()
    return path


async def test_version_payload_for_android(apk):
    async with _client() as c:
        resp = await c.get("/api/v1/client/version?platform=android&build=1998")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["latest_version"] == "1.0.0"
    assert data["latest_build"] == 1999
    assert data["min_supported_build"] == 1500
    assert data["update_available"] is True
    assert data["force_update"] is False
    assert data["sha256"] == hashlib.sha256(apk.read_bytes()).hexdigest()
    assert data["file_size_bytes"] == apk.stat().st_size
    assert data["file_size_mb"] == round(apk.stat().st_size / (1024 * 1024), 1)
    assert data["download_url"] == (
        "https://sub.example.test/static/downloads/KOGateway-arm64-v8a.apk"
    )
    assert data["fallback_page_url"] == "https://sub.example.test/download"
    notes = data["release_notes"]
    assert notes["title"]
    assert notes["summary"]
    assert isinstance(notes["changes"], list) and notes["changes"]


async def test_force_update_and_uptodate(apk):
    async with _client() as c:
        old = (await c.get("/api/v1/client/version?platform=android&build=1400")).json()
        fresh = (await c.get("/api/v1/client/version?platform=android&build=1999")).json()
    assert old["update_available"] is True
    assert old["force_update"] is True
    assert fresh["update_available"] is False
    assert fresh["force_update"] is False


async def test_other_platforms_do_not_update(apk):
    async with _client() as c:
        resp = await c.get("/api/v1/client/version?platform=ios&build=1")
    data = resp.json()
    assert data["update_available"] is False
    assert data["force_update"] is False


async def test_sha256_is_cached_by_mtime(apk, monkeypatch):
    calls = {"count": 0}
    real = api_miniapp._sha256_file

    def counting(path):
        calls["count"] += 1
        return real(path)

    monkeypatch.setattr(api_miniapp, "_sha256_file", counting)
    async with _client() as c:
        first = (await c.get("/api/v1/client/version?platform=android&build=1")).json()
        second = (await c.get("/api/v1/client/version?platform=android&build=1")).json()
    assert first["sha256"] == second["sha256"]
    assert calls["count"] == 1


async def test_missing_apk_offers_no_update(tmp_path, monkeypatch):
    monkeypatch.setattr(api_miniapp, "CLIENT_APK_PATH", str(tmp_path / "missing.apk"))
    api_miniapp._apk_meta_cache.clear()
    async with _client() as c:
        resp = await c.get("/api/v1/client/version?platform=android&build=1")
    data = resp.json()
    assert data["update_available"] is False
    assert data["force_update"] is False
    assert data["sha256"] == ""
    assert data["file_size_bytes"] == 0
    assert data["file_size_mb"] == 0.0


async def test_invalid_build_is_treated_as_zero(apk):
    async with _client() as c:
        resp = await c.get("/api/v1/client/version?platform=android&build=oops")
    data = resp.json()
    assert data["update_available"] is True
    assert data["force_update"] is True


async def test_version_json_overrides_env_without_restart(apk, tmp_path, monkeypatch):
    manifest = tmp_path / "version.json"
    monkeypatch.setattr(api_miniapp, "CLIENT_VERSION_PATH", str(manifest))
    api_miniapp._version_cache.clear()

    manifest.write_text(
        '{"latest_build": 42, "latest_version": "1.1.0", "apk_version_code": 2042}',
        encoding="utf-8",
    )
    async with _client() as c:
        first = (await c.get("/api/v1/client/version?platform=android&build=1999")).json()

    assert first["latest_build"] == 42
    assert first["latest_version"] == "1.1.0"
    assert first["apk_version_code"] == 2042
    assert first["update_available"] is True
    assert first["release_notes"]["title"] == "K.O. Gateway 1.1.0"

    manifest.write_text(
        '{"latest_build": 43, "latest_version": "1.2.0", "apk_version_code": 2043}',
        encoding="utf-8",
    )
    os.utime(manifest, ns=(manifest.stat().st_atime_ns, manifest.stat().st_mtime_ns + 1_000_000))
    async with _client() as c:
        second = (await c.get("/api/v1/client/version?platform=android&build=1999")).json()

    assert second["latest_build"] == 43
    assert second["latest_version"] == "1.2.0"
    assert second["apk_version_code"] == 2043


async def test_broken_version_json_falls_back_to_env(apk, tmp_path, monkeypatch):
    manifest = tmp_path / "version.json"
    manifest.write_text("{not-json", encoding="utf-8")
    monkeypatch.setattr(api_miniapp, "CLIENT_VERSION_PATH", str(manifest))
    api_miniapp._version_cache.clear()

    async with _client() as c:
        data = (await c.get("/api/v1/client/version?platform=android&build=1")).json()

    assert data["latest_version"] == "1.0.0"
    assert data["latest_build"] == 1999
    assert data["apk_version_code"] == 1999


async def test_version_json_apk_code_keeps_current_build_up_to_date(apk, tmp_path, monkeypatch):
    manifest = tmp_path / "version.json"
    manifest.write_text(
        '{"latest_build": 7, "latest_version": "1.0.1", "apk_version_code": 1999}',
        encoding="utf-8",
    )
    monkeypatch.setattr(api_miniapp, "CLIENT_VERSION_PATH", str(manifest))
    api_miniapp._version_cache.clear()

    async with _client() as c:
        data = (await c.get("/api/v1/client/version?platform=android&build=1999")).json()

    assert data["latest_build"] == 7
    assert data["apk_version_code"] == 1999
    assert data["update_available"] is False


async def test_manifest_code_must_be_the_real_apk_version_code(apk, tmp_path, monkeypatch):
    """versionCode у KOGateway — VERSION_CODE*1000 (1.0.10 -> 10001000).

    Манифест с 10001 предлагал обновление, а проверка архива отбивала его:
    «версия загруженного не совпадает с ожидаемой». Сравнение идёт по
    apk_version_code, и установленная сборка должна считаться актуальной.
    """
    manifest = tmp_path / "version.json"
    manifest.write_text(
        '{"latest_build": 10001000, "latest_version": "1.0.10", "apk_version_code": 10001000}',
        encoding="utf-8",
    )
    monkeypatch.setattr(api_miniapp, "CLIENT_VERSION_PATH", str(manifest))
    api_miniapp._version_cache.clear()

    async with _client() as c:
        older = (await c.get("/api/v1/client/version?platform=android&build=10000000")).json()
        current = (await c.get("/api/v1/client/version?platform=android&build=10001000")).json()

    assert older["update_available"] is True
    assert older["apk_version_code"] == 10001000
    assert current["update_available"] is False


async def test_32bit_tv_gets_the_v7a_build(apk, monkeypatch):
    """Телевизор на armeabi-v7a не должен получать arm64: он его даже не разберёт."""
    tv = apk.parent / "KOGateway-armeabi-v7a.apk"
    tv.write_bytes(b"PK\x03\x04tv-apk" * 512)
    api_miniapp._apk_meta_cache.clear()

    async with _client() as c:
        data = (
            await c.get("/api/v1/client/version?platform=android&build=1&abi=armeabi-v7a")
        ).json()

    assert data["abi"] == "armeabi-v7a"
    assert data["download_url"].endswith("/static/downloads/KOGateway-armeabi-v7a.apk")
    assert data["sha256"] == hashlib.sha256(tv.read_bytes()).hexdigest()
    assert data["file_size_bytes"] == tv.stat().st_size
    assert "abi=armeabi-v7a" in data["delta_url"]
    assert "abi=armeabi-v7a" in data["delta_range_url"]


async def test_unknown_abi_keeps_arm64_default(apk):
    async with _client() as c:
        data = (
            await c.get("/api/v1/client/version?platform=android&build=1&abi=mips")
        ).json()

    assert data["abi"] == "arm64-v8a"
    assert data["download_url"].endswith("/static/downloads/KOGateway-arm64-v8a.apk")


async def test_v7a_build_missing_offers_no_update(apk):
    """Если 32-битной сборки нет на диске, лучше не предлагать обновление вовсе."""
    async with _client() as c:
        data = (
            await c.get("/api/v1/client/version?platform=android&build=1&abi=armeabi-v7a")
        ).json()

    assert data["update_available"] is False
    assert data["file_size_bytes"] == 0
