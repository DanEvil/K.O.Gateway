"""WDTT restored in the smart subscription, and /s/{token} under a 100-client burst."""

import asyncio
import base64
import json
import time
from datetime import datetime

import httpx
import pytest

import app.main as main
from app.services import sub_generator as sg
from app.main import app
from app.services.aivpn import (
    aivpn_link_payload,
    build_aivpn_uri,
    extract_aivpn_uri,
    is_valid_aivpn_uri,
)


CFG = {
    "VLESS_ENABLED": True,
    "VLESS_SERVER": "vpn.example.test",
    "VLESS_PORT": 443,
    "VLESS_UUID": "00000000-0000-4000-8000-000000000001",
    "VLESS_SECURITY": "reality",
    "VLESS_PROTOCOL": "tcp",
    "VLESS_TLS": True,
    "VLESS_SNI": "ya.ru",
    "VLESS_FINGERPRINT": "chrome",
    "VLESS_PUBLIC_KEY": "548I0GTHLzkd0NomvWWUKwIHTJPm3BIOi2gPjJRbS2A",
    "VLESS_SHORT_ID": "deadbeef",
    "VLESS_FLOW": "xtls-rprx-vision",
    "VLESS_PER_USER": False,
    "VLESS_XHTTP_ENABLED": False,
    "EXTRA_SINGBOX_OUTBOUNDS": "",
    "SUB_URLTEST_URL": "",
    "BRAND_NAME": "K.O. Gateway",
}


class _Cfg:
    def __getattr__(self, name):
        return CFG.get(name, "")


def test_wdtt_windows_link_fills_zero_local_port():
    raw = "wdtt://1.2.3.4:56000:56001:0:user%2Fpass:h1,h2#PWDTT"
    fixed = sg._wdtt_windows_link(raw)
    fields = fixed[len("wdtt://"):].split("#")[0].split(":")
    assert fields[:4] == ["1.2.3.4", "56000", "56001", "9000"]
    assert fields[4] == "user%2Fpass"
    assert fields[5] == "h1,h2"
    assert fixed.endswith("#PWDTT")
    already_ok = "wdtt://1.2.3.4:56000:56001:9000:p:h"
    assert sg._wdtt_windows_link(already_ok) == already_ok
    assert sg._wdtt_windows_link("garbage") == "garbage"


def test_wdtt_link_with_name_sets_server_name_fragment():
    """Имя сервера для VK Turn Proxy живёт во фрагменте ``#…``."""
    from urllib.parse import unquote

    raw = "wdtt://1.2.3.4:56000:56001:9000:pw:h1,h2"
    out = sg.wdtt_link_with_name(raw, "K.O. Gateway 1a2b3c")
    body, sep, name = out[len("wdtt://"):].partition("#")
    assert sep == "#"
    assert body == "1.2.3.4:56000:56001:9000:pw:h1,h2"
    assert unquote(name) == "K.O. Gateway 1a2b3c"
    # Пустое имя не плодит «#» и не трогает поля.
    assert sg.wdtt_link_with_name(raw, "   ") == raw
    # Панельное имя перекрывается нашим, а не дублируется.
    assert (
        sg.wdtt_link_with_name("wdtt://1.2.3.4:56000:56001:9000:pw:h1#Old", "New")
        == "wdtt://1.2.3.4:56000:56001:9000:pw:h1#New"
    )
    assert sg.wdtt_link_with_name("garbage", "New") == "garbage"


def test_wdtt_link_is_ready_ignores_panel_placeholder():
    assert sg.wdtt_link_is_ready("wdtt://1.2.3.4:56000:56001:9000:pw:h1")
    assert sg.wdtt_link_is_ready("wdtt://1.2.3.4:56000:56001:9000:pw:h1,h2")
    assert not sg.wdtt_link_is_ready("wdtt://1.2.3.4:56000:56001:0:pw:VK_HASH")
    assert not sg.wdtt_link_is_ready("wdtt://1.2.3.4:56000:56001:9000:pw:")
    assert not sg.wdtt_link_is_ready("")


def test_wdtt_fallback_link_without_hash_is_not_ready():
    """Аварийная ссылка без панели: последнее поле — пароль, а не хеш."""
    fallback = "wdtt://1.2.3.4:56000:56001:9000:pw"
    assert sg._wdtt_link_hashes(fallback) == []
    assert not sg.wdtt_link_is_ready(fallback)
    assert sg._wdtt_link_parts(fallback)["hash"] == ""


def test_wdtt_outbound_from_colon_link():
    out = sg._wdtt_outbound_from_link(
        "wdtt://1.2.3.4:56000:56001:9000:user%2Fpass:h1,h2#WDTT"
    )
    assert out is not None
    assert out["type"] == "wdttplus"
    assert out["peer"] == "1.2.3.4:56000"
    assert out["wg_port"] == 56001 and out["local_port"] == 9000
    assert out["password"] == "user/pass"
    assert out["hashes"] == "h1,h2"
    assert out["hash_source"] == "auto"
    assert out["legacy"] is True and out["engine"] == "qwdtt"


def test_wdtt_outbound_defaults_and_bad_links():
    """A link with no VK call hash is not emitted: the profile could not connect."""
    assert sg._wdtt_outbound_from_link("wdtt://host:56000:0:0:pw") is None
    assert sg._wdtt_outbound_from_link("wdtt://host:56000:0:0:pw:VK_HASH") is None
    assert sg._wdtt_outbound_from_link("wdtt://host") is None
    assert sg._wdtt_outbound_from_link("") is None
    out = sg._wdtt_outbound_from_link("wdtt://host:56000:0:0:pw:h1,VK_HASH")
    assert out["wg_port"] == 56001 and out["local_port"] == 9000
    assert out["hashes"] == "h1"


def test_wdtt_outbound_parses_qwdtt_export():
    """Android-подписка может принести qwdtt://config?… — поля те же."""
    link = (
        "qwdtt://config?peer=78.17.16.23%3A56000&pass=pw&hashes=h1%2Ch2"
        "&mode=raw&raw_port=56003&workers=18&obfs=video"
    )
    assert sg._wdtt_link_hashes(link) == ["h1", "h2"]
    out = sg._wdtt_outbound_from_link(link)
    assert out["peer"] == "78.17.16.23:56000"
    assert out["password"] == "pw" and out["hashes"] == "h1,h2"
    assert out["raw_port"] == 56003
    assert out["wg_port"] == 56001, "raw_port из qwdtt не должен подменять WG-порт"
    assert out["engine"] == "qwdtt" and out["legacy"] is True


def test_wdtt_link_hash_injection_keeps_name():
    link = "wdtt://9.9.9.9:56000:56001:9000:pw:VK_HASH#Moscow"
    assert sg._wdtt_link_hashes(link) == []
    filled = sg._wdtt_link_with_hashes(link, ["h1", "h2"])
    assert filled == "wdtt://9.9.9.9:56000:56001:9000:pw:h1,h2#Moscow"
    assert sg._wdtt_link_hashes(filled) == ["h1", "h2"]
    assert sg._wdtt_link_with_hashes(filled, []) == filled


def test_android_subscription_carries_wdtt_profile():
    body = sg.build_smart_subscription(
        "android", "K.O. Gateway", cfg=_Cfg(),
        wdtt_link="wdtt://9.9.9.9:56000:56001:9000:pw:h1",
    )
    profile = json.loads(body)
    wdtt = next(o for o in profile["outbounds"] if o["type"] == "wdttplus")
    urltest = next(o for o in profile["outbounds"] if o["type"] == "urltest")
    assert wdtt["peer"] == "9.9.9.9:56000"
    assert wdtt["tag"] in urltest["outbounds"]


def test_ios_subscription_routes_wdtt_through_loopback_socks():
    """Libbox has no wdttplus type: iOS gets a stock socks slot on the engine port."""
    body = sg.build_smart_subscription(
        "ios", "K.O. Gateway", cfg=_Cfg(),
        wdtt_link="wdtt://9.9.9.9:56000:56001:9000:pw:h1",
    )
    profile = json.loads(body)
    types = [o["type"] for o in profile["outbounds"]]
    assert "wdttplus" not in types
    socks = next(o for o in profile["outbounds"] if o["type"] == "socks")
    assert socks["tag"] == "1-wdtt"
    assert socks["server"] == "127.0.0.1" and socks["server_port"] == 19001
    urltest = next(o for o in profile["outbounds"] if o["type"] == "urltest")
    assert "1-wdtt" in urltest["outbounds"]


def test_ios_subscription_with_wdtt_is_wdtt_only():
    """iOS пока живёт только на WDTT: ни VLESS, ни CallBridge, ни резервов."""
    body = sg.build_smart_subscription(
        "ios", "K.O. Gateway", cfg=_Cfg(),
        wdtt_link="wdtt://9.9.9.9:56000:56001:9000:pw:h1",
    )
    profile = json.loads(body)
    urltest = next(o for o in profile["outbounds"] if o["type"] == "urltest")
    assert urltest["outbounds"] == ["1-wdtt"]
    tags = [o.get("tag") for o in profile["outbounds"]]
    assert "reserve-manual" not in tags
    types = {o["type"] for o in profile["outbounds"]}
    assert types <= {"urltest", "socks", "direct"}, types
    assert profile["route"]["final"] == "auto-select"


def test_ios_subscription_without_link_has_no_socks_slot():
    body = sg.build_smart_subscription("ios", "K.O. Gateway", cfg=_Cfg())
    profile = json.loads(body)
    types = [o["type"] for o in profile["outbounds"]]
    tags = [o.get("tag") for o in profile["outbounds"]]
    assert "wdttplus" not in types
    assert "1-wdtt" not in tags, "без WDTT-ключа loopback-слота быть не должно"


def test_stock_validation_prunes_native_transports():
    profile = {
        "outbounds": [
            {"type": "urltest", "tag": "auto-select", "outbounds": ["1-wdtt", "0-vless"]},
            {"type": "wdttplus", "tag": "1-wdtt", "peer": "1.2.3.4:56000"},
            {"type": "vless", "tag": "0-vless", "server": "x"},
            {"type": "selector", "tag": "reserve-manual", "outbounds": ["r-trusttunnel"]},
            {"type": "trusttunnel", "tag": "r-trusttunnel", "server": "x"},
            {"type": "direct", "tag": "direct"},
        ],
        "route": {"rules": [{"outbound": "r-trusttunnel"}], "final": "1-wdtt"},
    }
    cleaned = json.loads(sg._stock_outbound_text(json.dumps(profile)))
    tags = [o["tag"] for o in cleaned["outbounds"]]
    assert "1-wdtt" not in tags and "r-trusttunnel" not in tags
    assert "auto-select" in tags and "direct" in tags
    auto = next(o for o in cleaned["outbounds"] if o["tag"] == "auto-select")
    assert auto["outbounds"] == ["0-vless"]
    selector = next(o for o in cleaned["outbounds"] if o["tag"] == "reserve-manual")
    assert selector["outbounds"] == ["direct"]
    assert cleaned["route"]["final"] == "auto-select"
    assert cleaned["route"]["rules"][0]["outbound"] == "auto-select"


def test_stock_validation_keeps_profile_without_native_types():
    text = sg.build_smart_subscription("ios", "K.O. Gateway", cfg=_Cfg())
    assert sg._stock_outbound_text(text) == text


class FakeRedis:
    def __init__(self):
        self.values = {}

    async def get(self, key):
        return self.values.get(key)

    async def set(self, key, value, ex=0):
        self.values[key] = value

    async def smembers(self, key):
        return set()

    async def keys(self, pattern):
        return []

    async def delete(self, *keys):
        return 0


async def test_resolve_link_fills_hash_from_vk_issued(monkeypatch):
    import bot as bot_mod
    import app.db.database as db_mod

    class FakeClient:
        pass

    async def fake_get_client(_server_id):
        return FakeClient()

    async def fake_links_json(_client, _password):
        return {"android": "wdtt://1.2.3.4:56000:56001:9000:pw:VK_HASH#Node"}

    async def fake_hashes(password):
        assert password == "pw"
        return ["h1", "h2"]

    monkeypatch.setattr(bot_mod, "get_client", fake_get_client)
    monkeypatch.setattr(bot_mod, "links_json", fake_links_json)
    monkeypatch.setattr(db_mod, "vk_hashes_for_user", fake_hashes)

    generator = sg.SubGenerator(FakeRedis())
    user = {"telegram_id": 1, "wdtt_password": "pw", "server_id": 3}
    link = await generator.resolve_wdtt_link(user, "android")
    # Android получает qwdtt://config?… (query-форма несёт obfs/workers),
    # а VK-хеши из журнала добираются в оба формата.
    assert link.startswith("qwdtt://config?")
    assert "hashes=h1%2Ch2" in link or "hashes=h1,h2" in link
    ios_link = await generator.resolve_wdtt_link(user, "ios")
    assert ios_link == ""


async def test_hundred_clients_burst(monkeypatch):
    redis = FakeRedis()

    async def customer_for(token):
        index = int(token.split("-")[1])
        return {
            "telegram_id": 1000 + index,
            "wdtt_password": f"pw-{index}",
            "server_id": 1,
            "expires_at": int(datetime.now().timestamp()) + 3600,
            "sub_token": token,
        }

    async def passthrough(customer):
        return customer

    async def no_servers(self, *args, **kwargs):
        return []

    async def no_server(_sid):
        return None

    monkeypatch.setattr(main, "get_customer_by_subscription_token", customer_for)
    monkeypatch.setattr(main, "ensure_customer_profiles", passthrough)
    monkeypatch.setattr(main.bot, "redis_client", redis)
    for key, value in CFG.items():
        monkeypatch.setattr(main.config, key, value)
    monkeypatch.setattr(sg, "validate_config", lambda text: True)
    monkeypatch.setattr("app.db.database.get_server", no_server)
    from app.services.geo_balancer import GeoBalancer

    monkeypatch.setattr(GeoBalancer, "rank_servers", no_servers)

    async def fake_link(self, user, platform, server=None):
        return f"wdtt://10.0.0.1:56000:56001:9000:{user['wdtt_password']}:h1,h2"

    monkeypatch.setattr(sg.SubGenerator, "resolve_wdtt_link", fake_link)

    tokens = [f"tok-{i}" for i in range(100)]
    started = time.monotonic()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://t"
    ) as client:
        responses = await asyncio.gather(
            *(
                client.get(
                    f"/s/{token}",
                    headers={"User-Agent": "KOGateway/1.0 (Android)"},
                )
                for token in tokens
            )
        )
    elapsed = time.monotonic() - started

    assert all(r.status_code == 200 for r in responses)
    for index, response in enumerate(responses):
        profile = json.loads(response.text)
        # WDTT едет и в теле профиля (нативный wdttplus), и в заголовке
        # X-WDTT-Link (base64url без padding) — паритет с iOS-расширением.
        wdtt_out = [o for o in profile["outbounds"] if o.get("type") == "wdttplus"]
        assert len(wdtt_out) == 1, f"wdttplus missing for request {index}"
        auto = next(o for o in profile["outbounds"] if o.get("tag") == "auto-select")
        assert "0-wdtt" in auto["outbounds"]
        header = response.headers.get("x-wdtt-link", "")
        assert header, f"no X-WDTT-Link for request {index}"
        padded = header + "=" * (-len(header) % 4)
        decoded = base64.urlsafe_b64decode(padded).decode("utf-8")
        assert decoded.startswith("wdtt://")
        assert f":{f'pw-{index}'}:" in decoded
    assert elapsed < 30, f"burst took {elapsed:.1f}s"

# ---------------------------------------------------------------------------
# Task 1: native OpenFlux and AIVPN outbounds
# ---------------------------------------------------------------------------

def _aivpn_key() -> str:
    return build_aivpn_uri(
        "1.2.3.4", 8443, "c2VydmVyLXB1YmtleQ", psk="Y2xpZW50LXBzay0wMDE", client_ip="10.8.0.2"
    )


def test_aivpn_key_is_base64url_json():
    key = _aivpn_key()
    assert key.startswith("aivpn://") and "=" not in key
    payload = aivpn_link_payload(key)
    assert payload == {
        "s": "1.2.3.4:8443",
        "k": "c2VydmVyLXB1YmtleQ",
        "p": "Y2xpZW50LXBzay0wMDE",
        "i": "10.8.0.2",
    }


def test_aivpn_rejects_old_vless_style_value():
    assert is_valid_aivpn_uri("aivpn://client@1.2.3.4:8443?security=reality#win") is False
    assert is_valid_aivpn_uri("") is False
    assert is_valid_aivpn_uri("aivpn://bm90LWpzb24") is False


def test_extract_aivpn_uri_from_cli_output():
    key = _aivpn_key()
    output = f"Client tg42 added\nConnection key: {key}\nKeep it safe.\n"
    assert extract_aivpn_uri(output) == key


def test_android_subscription_carries_aivpn_reserve():
    key = _aivpn_key()
    profile = json.loads(sg.build_smart_subscription(
        "android", "K.O. Gateway", cfg=_Cfg(), user={"telegram_id": 7, "aivpn_uri": key},
    ))
    out = next(o for o in profile["outbounds"] if o.get("type") == "aivpn")
    assert out["key"] == key and out["tag"] == "r-aivpn" and out["mask"] == "auto"
    auto = next(o for o in profile["outbounds"] if o.get("tag") == "auto-select")
    assert "r-aivpn" in auto["outbounds"], "AIVPN должен быть в автовыборе, а не только в ручном резерве"
    reserve = next(o for o in profile["outbounds"] if o.get("tag") == "reserve-manual")
    assert "r-aivpn" not in reserve["outbounds"], "дублировать AIVPN в резерве не нужно"
    ios = json.loads(sg.build_smart_subscription(
        "ios", "K.O. Gateway", cfg=_Cfg(), user={"telegram_id": 7, "aivpn_uri": key},
    ))
    assert "aivpn" not in [o.get("type") for o in ios["outbounds"]]


def test_dead_aivpn_key_is_not_emitted():
    profile = json.loads(sg.build_smart_subscription(
        "android", "K.O. Gateway", cfg=_Cfg(),
        user={"telegram_id": 7, "aivpn_uri": "aivpn://client@1.2.3.4:8443?security=reality#win"},
    ))
    assert "aivpn" not in [o.get("type") for o in profile["outbounds"]]


