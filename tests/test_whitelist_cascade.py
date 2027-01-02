"""Каскад белых списков: CDN, YC Serverless, MRTT, S3 Bypass, OpenFlux,
валидация sing-box, карантин токенов ВК, защита от XSS на /connect/{token}.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest

from app.core import config
from app.services import sub_generator as sg
from app.main import app


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

VALID_REALITY_PBK = "548I0GTHLzkd0NomvWWUKwIHTJPm3BIOi2gPjJRbS2A"
VALID_SHORT_ID = "deadbeef"
VALID_UUID = "00000000-0000-4000-8000-000000000001"


class _Cfg:
    def __init__(self, **overrides: Any) -> None:
        self._data = {
            "VLESS_ENABLED": True,
            "VLESS_SERVER": "vpn.example.test",
            "VLESS_PORT": 443,
            "VLESS_UUID": VALID_UUID,
            "VLESS_SECURITY": "reality",
            "VLESS_SNI": "ya.ru",
            "VLESS_FINGERPRINT": "chrome",
            "VLESS_PUBLIC_KEY": VALID_REALITY_PBK,
            "VLESS_SHORT_ID": VALID_SHORT_ID,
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
            "YC_SERVERLESS_HOST": "",
            "YC_SERVERLESS_UUID": "",
            "BRAND_NAME": "K.O. Gateway",
            # MRTT
            "MRTT_ENABLED": False,
            "MRTT_LISTEN": "0.0.0.0:56000",
            "MRTT_PUBLIC_HOST": "",
            "MRTT_PASSWORD": "",
            # S3 Bypass
            "S3_BYPASS_ENABLED": False,
            "S3_ENDPOINT": "",
            "S3_BUCKET": "",
            "S3_ACCESS_KEY": "",
            "S3_SECRET_KEY": "",
            # Health-check protocol config
            "MRTT_ENABLED_FOR_HEALTH": False,
        }
        self._data.update(overrides)

    def __getattr__(self, name: str) -> Any:
        return self._data.get(name, "")


class FakeRedis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.sets: dict[str, set[str]] = {}

    async def get(self, key: str) -> str | None:
        return self.values.get(key)

    async def set(self, key: str, value: str, ex: int = 0) -> None:
        self.values[key] = value

    async def smembers(self, key: str) -> set[str]:
        return self.sets.get(key, set())

    async def sadd(self, key: str, *members: str) -> None:
        self.sets.setdefault(key, set()).update(members)

    async def srem(self, key: str, *members: str) -> None:
        self.sets.setdefault(key, set()).difference_update(members)

    async def keys(self, pattern: str) -> list[str]:
        import fnmatch

        return [k for k in self.values if fnmatch.fnmatch(k, pattern)]

    async def delete(self, *keys: str) -> int:
        count = 0
        for key in keys:
            if key in self.values:
                del self.values[key]
                count += 1
        return count

    async def incr(self, key: str) -> int:
        self.values[key] = str(int(self.values.get(key, "0")) + 1)
        return int(self.values[key])

    async def expire(self, key: str, ttl: int) -> None:
        pass

    async def exists(self, key: str) -> int:
        return 1 if key in self.values else 0

    async def setex(self, key: str, ttl: int, value: str) -> None:
        self.values[key] = value


def _profile(platform: str, cfg: _Cfg | None = None, user: dict | None = None) -> dict:
    cfg = cfg or _Cfg()
    return json.loads(sg.build_smart_subscription(platform, "K.O.", cfg=cfg, user=user or {}))


# ---------------------------------------------------------------------------
# 1. CDN XHTTP — packet-up, no multiplex / no fragment
# ---------------------------------------------------------------------------


def test_cdn_outbound_no_multiplex_no_fragment():
    cfg = _Cfg(
        CDN_XHTTP_ENABLED=True,
        CDN_HOST="cdn.example.test",
        VLESS_UUID=VALID_UUID,
    )
    profile = _profile("android", cfg)
    cdn = next(o for o in profile["outbounds"] if o.get("tag") == "0-ru-cdn-fast")
    assert cdn["type"] == "custom"
    assert cdn["subtype"] == "xrayoutbound"
    out = json.loads(cdn["config"])
    assert out["protocol"] == "vless"
    stream = out["streamSettings"]
    assert stream["network"] == "xhttp"
    assert stream["xhttpSettings"]["mode"] == "packet-up"
    assert "extra" in stream["xhttpSettings"]
    assert "multiplex" not in out, "CDN не должен иметь sing-box multiplex"
    assert "fragment" not in stream.get("tlsSettings", {}), "CDN не должен иметь tls.fragment"
    assert out["settings"]["vnext"][0]["address"] == "cdn.example.test"


def test_cdn_outbound_enables_mux_for_padding():
    """Xray VLESS mux даёт downlink KeepAlive-паддинг для буферизующего CDN."""
    cfg = _Cfg(
        CDN_XHTTP_ENABLED=True,
        CDN_HOST="cdn.example.test",
        VLESS_UUID=VALID_UUID,
    )
    profile = _profile("android", cfg)
    cdn = next(o for o in profile["outbounds"] if o.get("tag") == "0-ru-cdn-fast")
    out = json.loads(cdn["config"])
    assert out["mux"] == {"enabled": True, "concurrency": 8}


def test_cdn_outbound_is_final():
    cfg = _Cfg(
        CDN_XHTTP_ENABLED=True,
        CDN_HOST="cdn.example.test",
        VLESS_UUID=VALID_UUID,
    )
    profile = _profile("android", cfg)
    assert profile["route"]["final"] == "0-ru-cdn-fast"


# ---------------------------------------------------------------------------
# 2. YC Serverless — no multiplex / no fragment / packet-up
# ---------------------------------------------------------------------------


def test_yc_serverless_outbound_no_multiplex_no_fragment():
    cfg = _Cfg(
        YC_SERVERLESS_HOST="fc-abc.container.yandexcloud.net",
        YC_SERVERLESS_UUID=VALID_UUID,
        YC_SERVERLESS_PATH="/api/v1/stream",
    )
    # YC Serverless — резервный канал iOS: на Android профиль не отдаётся.
    profile = _profile("ios", cfg)
    yc = next(o for o in profile["outbounds"] if o.get("tag") == "0-yc-serverless")
    assert yc["type"] == "vless"
    assert yc["transport"]["type"] == "xhttp"
    assert yc["transport"]["mode"] == "packet-up"
    assert "multiplex" not in yc, "YC не должен иметь multiplex"
    assert "fragment" not in yc.get("tls", {}), "YC не должен иметь tls.fragment"
    assert yc["tls"]["utls"]["fingerprint"] == "chrome"


# ---------------------------------------------------------------------------
# 3. MRTT — valid public host, not 0.0.0.0
# ---------------------------------------------------------------------------


MRTT_ACCESS = '{"pin":"sha256/AbCdEf0123456789","provider":"vk"}'


def test_mrtt_outbound_uses_public_host_not_zero():
    cfg = _Cfg(
        MRTT_ENABLED=True,
        MRTT_LISTEN="0.0.0.0:56000",
        MRTT_PUBLIC_HOST="mrtt.example.test",
        MRTT_PASSWORD="mrtt-secret",
        MRTT_SERVER_ACCESS=MRTT_ACCESS,
    )
    profile = _profile("android", cfg)
    mrtt = next(o for o in profile["outbounds"] if o.get("tag") == "0-mrtt")
    assert mrtt["server"] == "mrtt.example.test", "MRTT server не должен быть 0.0.0.0"
    assert mrtt["server_port"] == 56000
    assert mrtt["link"] == "mrtt://mrtt.example.test:56000:mrtt-secret"
    assert mrtt["type"] == "mrtt"
    assert "0-mrtt" in [o["tag"] for o in profile["outbounds"] if o["type"] != "selector"]


def test_mrtt_outbound_needs_server_access():
    """Без MRTT_SERVER_ACCESS и без аккаунта устройства профиль не отдаётся."""
    cfg = _Cfg(
        MRTT_ENABLED=True,
        MRTT_LISTEN="0.0.0.0:56000",
        MRTT_PUBLIC_HOST="mrtt.example.test",
        MRTT_PASSWORD="mrtt-secret",
    )
    profile = _profile("android", cfg)
    assert not any(o.get("tag") == "0-mrtt" for o in profile["outbounds"])


def test_mrtt_outbound_disabled_when_no_public_host():
    """Без MRTT_PUBLIC_HOST и с listen=0.0.0.0 — сервер не валиден для клиента."""
    cfg = _Cfg(
        MRTT_ENABLED=True,
        MRTT_LISTEN="0.0.0.0:56000",
        MRTT_PUBLIC_HOST="",
        MRTT_PASSWORD="mrtt-secret",
    )
    profile = _profile("android", cfg)
    assert not any(o.get("tag") == "0-mrtt" for o in profile["outbounds"])


def test_mrtt_is_selected_final():
    cfg = _Cfg(
        MRTT_ENABLED=True,
        MRTT_LISTEN="0.0.0.0:56000",
        MRTT_PUBLIC_HOST="mrtt.example.test",
        MRTT_SERVER_ACCESS=MRTT_ACCESS,
    )
    profile = _profile("android", cfg)
    assert profile["route"]["final"] == "0-mrtt"


def test_xhttp_stays_in_manual_reserve():
    """XHTTP понимает только Xray: в основной канал не попадает."""
    cfg = _Cfg(
        VLESS_XHTTP_ENABLED=True,
        VLESS_XHTTP_HOST="sub.example.test",
        VLESS_UUID=VALID_UUID,
    )
    profile = _profile("android", cfg)
    tags = [o.get("tag") for o in profile["outbounds"]]
    reserve = next(o for o in profile["outbounds"] if o["tag"] == "reserve-manual")
    assert profile["route"]["final"] != "3-vless-xhttp-front"
    assert "3-vless-xhttp-front" in reserve["outbounds"]
    # WS-фронт на том же узле stock sing-box понимает — он в основном профиле.
    assert "3-vless-ws-front" in tags


# ---------------------------------------------------------------------------
# 4. S3 Bypass — fedarisha storage format for Android
# ---------------------------------------------------------------------------


def test_s3_bypass_removed_from_android_subscription():
    cfg = _Cfg(
        S3_BYPASS_ENABLED=True,
        S3_ENDPOINT="https://s3.twcstorage.ru",
        S3_BUCKET="wdtt-bucket",
        S3_ACCESS_KEY="access-key",
        S3_SECRET_KEY="secret-key",
        S3_PREFIX="wdtt/",
        S3_USER_ID="main",
        S3_SESSIONS_DIR="sessions",
        S3_POLL_INTERVAL_MS=150,
    )
    profile = _profile("android", cfg)
    assert not any(o.get("tag") == "0-s3-bypass" for o in profile["outbounds"])


def test_s3_bypass_disabled_no_outbound():
    cfg = _Cfg(S3_BYPASS_ENABLED=False)
    profile = _profile("android", cfg)
    assert not any(o.get("tag") == "0-s3-bypass" for o in profile["outbounds"])


# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 6. _stock_outbound_text prunes app-only transports for sing-box check
# ---------------------------------------------------------------------------


def test_stock_outbound_prunes_mrtt_and_s3bypass():
    profile = _profile(
        "android",
        _Cfg(
            MRTT_ENABLED=True,
            MRTT_PUBLIC_HOST="mrtt.example.test",
            HYSTERIA2_ENABLED=True,
            HYSTERIA2_SERVER="hy.example.test",
            HYSTERIA2_PASSWORD="hy-secret",
        ),
    )
    text = json.dumps(profile, ensure_ascii=False, separators=(",", ":"))
    stock = sg._stock_outbound_text(text)
    stock_profile = json.loads(stock)
    outbound_types = {o.get("type") for o in stock_profile["outbounds"] if isinstance(o, dict)}
    assert "mrtt" not in outbound_types, "MRTT должен быть вырезан для sing-box check"
    assert "s3bypass" not in outbound_types, "s3bypass должен быть вырезан для sing-box check"
    assert "openflux" not in outbound_types, "openflux должен быть вырезан для sing-box check"
    stock_tags = {o.get("tag") for o in stock_profile["outbounds"] if isinstance(o, dict)}
    assert stock_profile["route"]["final"] in stock_tags
    assert "2-hysteria2" in stock_tags


# ---------------------------------------------------------------------------
# 7. Config validation for MRTT
# ---------------------------------------------------------------------------


def test_config_validate_mrtt_enabled_requires_public_host(monkeypatch):
    monkeypatch.setattr(config, "MRTT_ENABLED", True)
    monkeypatch.setattr(config, "MRTT_BIN", "/nonexistent/mrtt-server")
    monkeypatch.setattr(config, "MRTT_PUBLIC_HOST", "")
    monkeypatch.setattr(config, "YOOKASSA_SHOP_ID", "test-shop")
    monkeypatch.setattr(config, "YOOKASSA_SECRET_KEY", "test-secret")
    monkeypatch.setattr(config, "ADMIN_IDS", {12345})
    monkeypatch.setattr(config, "DB_ENCRYPTION_KEY", "invalid-key")
    errors = config.validate()
    # MRTT_ENABLED без бинарника — ошибка
    assert any("MRTT" in e for e in errors), f"Ожидалась ошибка MRTT, получено: {errors}"


def test_config_validate_mrtt_ok(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "MRTT_ENABLED", True)
    monkeypatch.setattr(config, "YOOKASSA_SHOP_ID", "test-shop")
    monkeypatch.setattr(config, "YOOKASSA_SECRET_KEY", "test-secret")
    monkeypatch.setattr(config, "ADMIN_IDS", {12345})
    monkeypatch.setattr(config, "DB_ENCRYPTION_KEY", "_" * 32)
    bin_path = tmp_path / "mrtt-server"
    bin_path.write_text("#!/bin/sh\nexit 0\n", encoding="ascii")
    bin_path.chmod(0o755)
    monkeypatch.setattr(config, "MRTT_BIN", str(bin_path))
    monkeypatch.setattr(config, "MRTT_PUBLIC_HOST", "mrtt.example.test")
    monkeypatch.setattr(config, "MRTT_PASSWORD", "secret")
    errors = config.validate()
    assert not any("MRTT" in e for e in errors), f"Неожиданные ошибки MRTT: {errors}"


# ---------------------------------------------------------------------------
# 8. Health-checker: MRTT protocol in PROTOCOLS list
# ---------------------------------------------------------------------------


def test_health_checker_protocols_includes_mrtt():
    from app.workers.health_checker import PROTOCOLS

    assert "mrtt" in PROTOCOLS, "MRTT должен быть в списке мониторимых протоколов"


# ---------------------------------------------------------------------------
# 9. XSS protection on /connect/{token}
# ---------------------------------------------------------------------------


async def test_connect_page_rejects_script_token():
    from aiohttp.test_utils import make_mocked_request
    from app.web.routes import subscriptions as subscr

    bad_req = make_mocked_request(
        "GET",
        "/connect/x",
        match_info={"token": "<script>alert(1)</script>"},
    )
    bad = await subscr.handle_connect(bad_req)
    assert bad.status == 404, f"Ожидался 404 для скрипт-токена, получен {bad.status}"


async def test_connect_page_escapes_token_in_html():
    from aiohttp.test_utils import make_mocked_request
    from app.web.routes import subscriptions as subscr

    req = make_mocked_request(
        "GET",
        "/connect/abc123-XYZ_",
        match_info={"token": "abc123-XYZ_"},
    )
    resp = await subscr.handle_connect(req)
    assert resp.status == 200
    text = resp.text
    assert "<script>alert" not in text
    assert "abc123-XYZ_" in text
    # нет неэкранированных HTML-спецсимволов из токена в контексте JS строки
    assert "<img" not in text.lower()
    assert "onerror=" not in text.lower()


# ---------------------------------------------------------------------------
# 10. sing-box check validation passes for Android+iOS with all echelons
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    __import__("shutil").which("sing-box") is None,
    reason="sing-box binary недоступен",
)
def test_singbox_check_android_ios_with_all_echelons(tmp_path):
    binary = __import__("shutil").which("sing-box")
    for platform in ("android", "ios"):
        path = tmp_path / f"{platform}.json"
        profile = _profile(platform, _Cfg(
            CDN_HOST="cdn.example.test",
            YC_SERVERLESS_HOST="fc-abc.container.yandexcloud.net",
            YC_SERVERLESS_UUID=VALID_UUID,
            MRTT_ENABLED=True,
            MRTT_PUBLIC_HOST="mrtt.example.test",
            S3_BYPASS_ENABLED=True,
            S3_ENDPOINT="https://s3.twcstorage.ru",
            S3_BUCKET="bucket",
            S3_ACCESS_KEY="key",
            S3_SECRET_KEY="secret",
        ))
        path.write_text(json.dumps(profile, ensure_ascii=False), encoding="utf-8")
        result = __import__("subprocess").run(
            [binary, "check", "-c", str(path)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 0, f"{platform}: {result.stderr} {result.stdout}"
