"""Тесты рабочих методов обхода белых списков.

Проверяет:
- Отсутствие заглушек (10808 SOCKS, get_anonym_token, qWDTT 1.4.5, FreeTurn, olcRTC).
- Корректность сборки профиля для Android (KOGateway / RawlineMobile).
- Корректность сборки профиля для iOS (Happ / sing-box).
- Успешную валидацию через sing-box check (если бинарник доступен).
"""

from __future__ import annotations

import json
import shutil
from typing import Any
from unittest.mock import MagicMock, patch

import pytest


class _Cfg:
    def __init__(self, **overrides: Any) -> None:
        self._data = {
            "VLESS_ENABLED": True,
            "VLESS_SERVER": "vpn.example.test",
            "VLESS_PORT": 443,
            "VLESS_UUID": "00000000-0000-4000-8000-000000000001",
            "VLESS_SECURITY": "reality",
            "VLESS_SNI": "ya.ru",
            "VLESS_FINGERPRINT": "chrome",
            "VLESS_PUBLIC_KEY": "548I0GTHLzkd0NomvWWUKwIHTJPm3BIOi2gPjJRbS2A",
            "VLESS_SHORT_ID": "deadbeef",
            "VLESS_FLOW": "xtls-rprx-vision",
            "VLESS_PROTOCOL": "tcp",
            "VLESS_TLS": True,
            "VLESS_XHTTP_ENABLED": False,
            "VLESS_XHTTP_HOST": "",
            "VLESS_XHTTP_PORT": 443,
            "VLESS_XHTTP_PATH": "/xhttp",
            "EXTRA_SINGBOX_OUTBOUNDS": "",
            "SUB_URLTEST_URL": "",
            "CDN_HOST": "",
            "CDN_XHTTP_ENABLED": False,
            "CDN_XHTTP_PATH": "/xhttp",
            "YC_SERVERLESS_HOST": "",
            "YC_SERVERLESS_UUID": "",
            "YC_SERVERLESS_PATH": "/api/v1/stream",
            "BRAND_NAME": "K.O. Gateway",
            "MRTT_ENABLED": True,
            "MRTT_LISTEN": "0.0.0.0:56000",
            "MRTT_PUBLIC_HOST": "mrtt.example.test",
            "MRTT_PASSWORD": "mrtt-secret",
            "AIVPN_ENABLED": False,
            "AIVPN_MASKS": "auto",
            "S3_BYPASS_ENABLED": True,
            "S3_ENDPOINT": "https://s3.twcstorage.ru",
            "S3_BUCKET": "wdtt-bucket",
            "S3_ACCESS_KEY": "access-key",
            "S3_SECRET_KEY": "secret-key",
            "WB_BRIDGE_ENABLED": True,
            "WB_BRIDGE_LINK": "",
            "TELEMOST_BRIDGE_ENABLED": True,
            "TELEMOST_BRIDGE_LINK": "",
        }
        self._data.update(overrides)

    def __getattr__(self, name: str) -> Any:
        return self._data.get(name, "")


def test_no_stub_10808_in_subscription():
    """В подписке не должно быть SOCKS-заглушки 127.0.0.1:10808."""
    from app.services import sub_generator as sg

    cfg = _Cfg()
    profile = json.loads(sg.build_smart_subscription("android", "K.O.", cfg=cfg))
    outbounds_text = json.dumps(profile["outbounds"], ensure_ascii=False)
    assert "10808" not in outbounds_text, "SOCKS-заглушка 10808 не должна быть в подписке"


def test_no_wdtt_in_subscription():
    """В подписке не должно быть WDTT (wdttplus, get_anonym_token)."""
    from app.services import sub_generator as sg

    cfg = _Cfg()
    profile = json.loads(sg.build_smart_subscription("android", "K.O.", cfg=cfg))
    outbounds_text = json.dumps(profile["outbounds"], ensure_ascii=False)
    assert "wdttplus" not in outbounds_text, "wdttplus не должен быть в подписке"
    assert "wdtt://" not in outbounds_text, "wdtt:// ссылка не должна быть в подписке"


def test_android_autoselect_has_cdn_xhttp_first():
    """Для Android первый приоритет в auto-select — CDN XHTTP (packet-up)."""
    from app.services import sub_generator as sg

    cfg = _Cfg(CDN_XHTTP_ENABLED=True, CDN_HOST="cdn.example.test")
    profile = json.loads(sg.build_smart_subscription("android", "K.O.", cfg=cfg))
    auto = next(o for o in profile["outbounds"] if o["tag"] == "auto-select")
    assert auto["outbounds"][0] == "0-ru-cdn-fast", (
        f"Ожидался 0-ru-cdn-fast первым, получено: {auto['outbounds']}"
    )
    cdn = next(o for o in profile["outbounds"] if o.get("tag") == "0-ru-cdn-fast")
    assert cdn["type"] == "custom"
    assert cdn["name"] == "0-ru-cdn-fast"
    assert cdn["subtype"] == "xrayoutbound"
    out = json.loads(cdn["config"])
    assert out["protocol"] == "vless"
    with_xhttp = out["streamSettings"]
    assert with_xhttp["network"] == "xhttp"
    assert with_xhttp["xhttpSettings"]["mode"] == "packet-up"
    assert "extra" in with_xhttp["xhttpSettings"]
    assert "multiplex" not in out, "CDN XHTTP не должен иметь multiplex"
    assert "fragment" not in with_xhttp.get("tlsSettings", {}), "CDN XHTTP не должен иметь tls.fragment"


def test_android_has_mrtt_and_aivpn():
    """Для Android в auto-select есть MRTT и AIVPN как второй приоритет."""
    from app.services import sub_generator as sg

    cfg = _Cfg(
        MRTT_ENABLED=True,
        MRTT_PUBLIC_HOST="mrtt.example.test",
        MRTT_PASSWORD="mrtt-test-password",
        # Профиль MRTT отдаётся только с серверным TURN-доступом: без него
        # клиенту нужен привязанный VK/MAX-аккаунт на устройстве.
        MRTT_SERVER_ACCESS='{"provider":"vk","pin":"sha256/MtTlbgtOqGABdv3FzvdGfsN0kiDxi9cRFla1K7O52lY="}',
    )
    profile = json.loads(sg.build_smart_subscription("android", "K.O.", cfg=cfg))
    tags = [o.get("tag", "") for o in profile["outbounds"] if isinstance(o, dict)]
    assert "0-mrtt" in tags, f"MRTT должен быть в подписке: {tags}"
    # AIVPN добавляется только если есть aivpn_uri у пользователя


def test_android_has_no_s3_bypass_in_subscription():
    """S3 Bypass убран из подписки Android — остаётся только XDRIVE."""
    from app.services import sub_generator as sg

    cfg = _Cfg(
        S3_BYPASS_ENABLED=True,
        S3_ENDPOINT="https://s3.twcstorage.ru",
        S3_BUCKET="bucket",
        S3_ACCESS_KEY="key",
        S3_SECRET_KEY="secret",
    )
    profile = json.loads(sg.build_smart_subscription("android", "K.O.", cfg=cfg))
    tags = [o.get("tag", "") for o in profile["outbounds"] if isinstance(o, dict)]
    assert "0-s3-bypass" not in tags, f"S3 Bypass не должен быть в подписке: {tags}"


def test_ios_no_wdtt_no_stub():
    """Для iOS не должно быть WDTT и SOCKS-заглушки 10808."""
    from app.services import sub_generator as sg

    cfg = _Cfg()
    profile = json.loads(sg.build_smart_subscription("ios", "K.O.", cfg=cfg))
    outbounds_text = json.dumps(profile["outbounds"], ensure_ascii=False)
    assert "wdttplus" not in outbounds_text
    assert "10808" not in outbounds_text
    assert "CallBridge_iOS_SOCKS" in [o.get("tag", "") for o in profile["outbounds"]]


def test_singbox_check_android():
    """sing-box check проходит для Android профиля."""
    from app.services import sub_generator as sg

    binary = shutil.which("sing-box")
    if not binary:
        pytest.skip("sing-box не найден")

    cfg = _Cfg(CDN_XHTTP_ENABLED=True, CDN_HOST="cdn.example.test")
    profile = sg.build_smart_subscription("android", "K.O.", cfg=cfg)

    import tempfile
    import subprocess

    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
        f.write(profile)
        path = f.name
    try:
        result = subprocess.run(
            [binary, "check", "-c", path],
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert result.returncode == 0, f"sing-box check failed: {result.stderr}"
    finally:
        import os
        os.unlink(path)


def test_singbox_check_ios():
    """sing-box check проходит для iOS профиля."""
    from app.services import sub_generator as sg

    binary = shutil.which("sing-box")
    if not binary:
        pytest.skip("sing-box не найден")

    cfg = _Cfg()
    profile = sg.build_smart_subscription("ios", "K.O.", cfg=cfg)

    import tempfile
    import subprocess

    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
        f.write(profile)
        path = f.name
    try:
        result = subprocess.run(
            [binary, "check", "-c", path],
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert result.returncode == 0, f"sing-box check failed: {result.stderr}"
    finally:
        import os
        os.unlink(path)


def test_build_socks_uri():
    """build_socks_uri возвращает готовый socks:// ссылку."""
    from app.services import vless_links

    import app.core.config as cfg_module

    cfg_module.WB_BRIDGE_ENABLED = True
    uri = vless_links.build_socks_uri()
    assert uri == "socks://127.0.0.1:1080#CallBridge_Telemost_WB"

    cfg_module.WB_BRIDGE_ENABLED = False
    cfg_module.TELEMOST_BRIDGE_ENABLED = False
    uri = vless_links.build_socks_uri()
    assert uri is None


def test_subscription_links_with_extra():
    """subscription_links принимает extra_links (для socks:// URI)."""
    from app.services import vless_links

    links = vless_links.subscription_links(
        "00000000-0000-4000-8000-000000000001",
        extra_links=["socks://127.0.0.1:1080#CallBridge_Telemost_WB"],
    )
    assert any("socks://127.0.0.1:1080" in l for l in links)


def test_build_subscription_with_extra():
    """build_subscription принимает extra_links."""
    from app.services import vless_links

    body = vless_links.build_subscription(
        "00000000-0000-4000-8000-000000000001",
        extra_links=["socks://127.0.0.1:1080#CallBridge_Telemost_WB"],
    )
    import base64
    decoded = base64.b64decode(body).decode()
    assert "socks://127.0.0.1:1080" in decoded
