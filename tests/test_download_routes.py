"""Тесты выдачи клиентов: APK/Windows отдаются вложением, iOS — App Store и TestFlight."""
from pathlib import Path

import pytest
from fastapi.exceptions import HTTPException

from app.web.routes import api_client, pages


class _Req:
    """Минимальный Request для _app_links: нужен только base_url."""

    base_url = "https://auth.ko-gateway.ru/"
    headers = {}


async def test_download_apk_is_attachment_with_android_mime():
    if not Path(pages.APK_PATH).exists():
        pytest.skip("APK не залита в этом окружении")
    response = await pages.download_apk()
    headers = {k.lower(): v for k, v in response.headers.items()}

    assert response.media_type == "application/vnd.android.package-archive"
    assert headers["content-disposition"] == 'attachment; filename="KOGateway-arm64-v8a.apk"'
    assert headers["x-content-type-options"] == "nosniff"
    assert Path(pages.APK_PATH).stat().st_size > 0


def test_download_routes_allow_head():
    """HEAD нужен для превью ссылок: иначе запрос проваливается в legacy 404."""
    allowed = {
        route.path: route.methods
        for route in pages.router.routes
        if getattr(route, "path", "").startswith("/download/")
    }
    assert allowed["/download/apk"] == {"GET", "HEAD"}
    assert allowed["/download/tv"] == {"GET", "HEAD"}
    assert allowed["/download/universal"] == {"GET", "HEAD"}
    assert allowed["/download/windows"] == {"GET", "HEAD"}
    assert allowed["/download/windows/exe"] == {"GET", "HEAD"}
    assert allowed["/download/windows/core"] == {"GET", "HEAD"}


async def test_download_tv_apk_is_armeabi_attachment():
    """Android TV ставит только 32-битную сборку: отдельный файл и имя."""
    if not pages.TV_APK_PATH.exists():
        pytest.skip("32-битная APK-сборка не залита в этом окружении")
    response = await pages.download_tv_apk()
    headers = {k.lower(): v for k, v in response.headers.items()}

    assert response.media_type == "application/vnd.android.package-archive"
    assert headers["content-disposition"] == 'attachment; filename="KOGateway-armeabi-v7a.apk"'


def test_download_windows_exe_unpacks_single_binary():
    """На сайте Windows отдаётся одним .exe, без архива."""
    if not pages.WINDOWS_ZIP_PATH.exists():
        pytest.skip("архив Windows-клиента не собран в этом окружении")
    path = pages._ensure_windows_exe()
    assert path.name == "KOGateway.exe"
    assert path.stat().st_size > 0


async def test_download_windows_is_attachment_zip():
    if not pages.WINDOWS_ZIP_PATH.exists():
        pytest.skip("архив Windows-клиента не собран в этом окружении")
    response = await pages.download_windows()
    headers = {k.lower(): v for k, v in response.headers.items()}

    assert response.media_type == "application/zip"
    assert headers["content-disposition"] == 'attachment; filename="KOGateway-Windows.zip"'


async def test_download_apk_missing_file_is_404(monkeypatch, tmp_path):
    monkeypatch.setattr(pages, "APK_PATH", tmp_path / "missing.apk")

    with pytest.raises(HTTPException) as exc:
        await pages.download_apk()

    assert exc.value.status_code == 404


def test_app_links_use_download_endpoints_and_app_store():
    apps = api_client._app_links(_Req())

    assert apps["android"].endswith("/download/apk")
    assert apps["windows"].endswith("/download/windows/exe")
    # Основной клиент iPhone — VK Turn Proxy из TestFlight, TestFlight ставится
    # из App Store. Оба адреса приходят в мини-апп экраном «Скачать клиенты».
    assert apps["ios_vkturn"] == pages.config.APP_IOS_VKTURN_URL
    assert apps["ios_vkturn"].startswith("https://testflight.apple.com/join/")
    assert apps["ios_testflight"] == pages.config.APP_IOS_TESTFLIGHT_URL
    assert apps["ios_testflight"].startswith("https://apps.apple.com/")
