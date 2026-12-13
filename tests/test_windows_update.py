"""Автообновление Windows-клиента: контракт /api/v1/windows/version.

Установщик лежит на сайте, сервер читает его размер и sha256 на лету и
сравнивает build, который прислал клиент. Пока установщика нет, endpoint
обязан отвечать 200 «обновлений нет», иначе клиент видит ошибку сети.
"""

import hashlib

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
def setup_file(tmp_path, monkeypatch):
    path = tmp_path / "KOGateway-Setup.exe"
    path.write_bytes(b"MZsetup" * 2048)
    monkeypatch.setattr(api_miniapp, "WINDOWS_SETUP_PATH", str(path))
    monkeypatch.setattr(api_miniapp, "WINDOWS_VERSION_PATH", str(tmp_path / "windows.json"))
    api_miniapp._windows_manifest_cache.clear()
    api_miniapp._windows_setup_cache.clear()
    return path


def _write_manifest(tmp_path, payload: str) -> None:
    (tmp_path / "windows.json").write_text(payload, encoding="utf-8")
    api_miniapp._windows_manifest_cache.clear()


async def test_update_available_when_build_is_older(setup_file, tmp_path):
    _write_manifest(tmp_path, '{"latest_version": "0.3.3", "latest_build": 303}')
    async with _client() as c:
        resp = await c.get("/api/v1/windows/version?build=302")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["latest_version"] == "0.3.3"
    assert data["latest_build"] == 303
    assert data["update_available"] is True
    assert data["download_url"] == "https://sub.example.test/download/windows/exe"
    assert data["sha256"] == hashlib.sha256(setup_file.read_bytes()).hexdigest()
    assert data["file_size_bytes"] == setup_file.stat().st_size
    assert data["notes_url"] == "https://sub.example.test/download#windows"


async def test_current_build_is_not_nagged(setup_file, tmp_path):
    _write_manifest(tmp_path, '{"latest_version": "0.3.3", "latest_build": 303}')
    async with _client() as c:
        data = (await c.get("/api/v1/windows/version?build=303")).json()
    assert data["update_available"] is False


async def test_missing_installer_reports_no_update(tmp_path, monkeypatch):
    monkeypatch.setattr(api_miniapp, "WINDOWS_SETUP_PATH", str(tmp_path / "nope.exe"))
    monkeypatch.setattr(api_miniapp, "WINDOWS_VERSION_PATH", str(tmp_path / "windows.json"))
    api_miniapp._windows_manifest_cache.clear()
    api_miniapp._windows_setup_cache.clear()
    _write_manifest(tmp_path, '{"latest_version": "0.3.3", "latest_build": 303}')
    async with _client() as c:
        resp = await c.get("/api/v1/windows/version?build=1")
    assert resp.status_code == 200
    data = resp.json()
    assert data["update_available"] is False
    assert data["download_url"] == ""


async def test_broken_build_param_is_not_an_error(setup_file, tmp_path):
    _write_manifest(tmp_path, '{"latest_version": "0.3.3", "latest_build": 303}')
    async with _client() as c:
        resp = await c.get("/api/v1/windows/version?build=abc")
    assert resp.status_code == 200
    assert resp.json()["update_available"] is False
