"""Этап 2: AIVPN по формату RawlineCore, маски, OpenFlux и персональные UUID."""

import base64
import json
from types import SimpleNamespace

from app.services import link_converter, sub_generator as sg
from app.services.aivpn import (
    AIVPN_DEFAULT_MASKS,
    _key_from_mapping,
    aivpn_client_ip,
    build_aivpn_uri,
    is_valid_aivpn_uri,
)

SHARED_BS = "00000000-0000-4000-8000-000000000003"
SHARED_RU = "00000000-0000-4000-8000-000000000002"
PERSONAL = "11111111-1111-4111-8111-111111111111"
PUBLIC_KEY = "548I0GTHLzkd0NomvWWUKwIHTJPm3BIOi2gPjJRbS2A"

CFG = {
    "VLESS_ENABLED": True,
    "VLESS_SERVER": "vpn.example.test",
    "VLESS_PORT": 443,
    "VLESS_UUID": "00000000-0000-4000-8000-000000000001",
    "VLESS_SECURITY": "reality",
    "VLESS_SNI": "ya.ru",
    "VLESS_FINGERPRINT": "chrome",
    "VLESS_PUBLIC_KEY": PUBLIC_KEY,
    "VLESS_SHORT_ID": "deadbeef",
    "VLESS_FLOW": "xtls-rprx-vision",
    "VLESS_XHTTP_ENABLED": False,
    "OPENFLUX_BASE_LINK": "",
    "EXTRA_SINGBOX_OUTBOUNDS": "",
    "SUB_URLTEST_URL": "",
    "BRAND_NAME": "K.O. Gateway",
    "BS_ENTRY_ENABLED": True,
    "BS_ENTRY_HOST": "ru.example.test",
    "BS_ENTRY_PORT": 443,
    "BS_ENTRY_UUID": SHARED_BS,
    "BS_ENTRY_PUBLIC_KEY": PUBLIC_KEY,
    "BS_ENTRY_SHORT_ID": "cafebabe",
    "BS_ENTRY_SNI": "ya.ru",
    "BS_ENTRY_FLOW": "xtls-rprx-vision",
    "RU_EXIT_ENABLED": True,
    "RU_EXIT_HOST": "ru-exit.example.test",
    "RU_EXIT_PORT": 443,
    "RU_EXIT_UUID": SHARED_RU,
    "RU_EXIT_PUBLIC_KEY": PUBLIC_KEY,
    "RU_EXIT_SHORT_ID": "deadbeef",
    "RU_EXIT_SNI": "ya.ru",
    "RU_EXIT_FLOW": "xtls-rprx-vision",
}


class _Cfg:
    def __init__(self, **values):
        self.values = dict(CFG)
        self.values.update(values)

    def __getattr__(self, name):
        return self.values.get(name, "")


def _decode(key: str) -> dict:
    body = key.removeprefix("aivpn://")
    assert body and "=" not in body
    raw = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
    return json.loads(raw.decode("utf-8"))


def _profile(user: dict | None = None, openflux_link: str = "", **overrides) -> dict:
    return json.loads(
        sg.build_smart_subscription(
            "android",
            "K.O. Gateway",
            cfg=_Cfg(**overrides),
            user=user or {},
            openflux_link=openflux_link,
        )
    )


def _key() -> str:
    return build_aivpn_uri(
        "1.2.3.4",
        8443,
        "c2VydmVyLXB1YmtleQ",
        psk="Y2xpZW50LXBzay0wMDE",
        client_ip="10.8.0.2",
    )


def test_aivpn_wire_format_matches_rawlinecore():
    key = build_aivpn_uri(
        "203.0.113.5",
        8443,
        "c2VydmVyLXB1YmtleQ",
        psk="Y2xpZW50LXBzay0wMDE",
        client_ip="10.8.0.2",
        network={"client_ip": "10.8.0.2", "prefix_len": 24, "mtu": 1280},
        server_signing_key="c2lnbi1rZXk",
        mask_operator_pubkey="bWFzay1vcC1rZXk",
    )
    payload = _decode(key)
    assert payload == {
        "s": "203.0.113.5:8443",
        "k": "c2VydmVyLXB1YmtleQ",
        "p": "Y2xpZW50LXBzay0wMDE",
        "i": "10.8.0.2",
        "n": {"client_ip": "10.8.0.2", "prefix_len": 24, "mtu": 1280},
        "sk": "c2lnbi1rZXk",
        "mop": "bWFzay1vcC1rZXk",
    }
    assert aivpn_client_ip(payload) == "10.8.0.2"
    assert is_valid_aivpn_uri(key)


def test_aivpn_key_without_client_ip_is_dead():
    key = build_aivpn_uri("203.0.113.5", 8443, "c2VydmVyLXB1YmtleQ")
    payload = _decode(key)
    assert "i" not in payload
    assert is_valid_aivpn_uri(key) is False
    assert sg._aivpn_outbounds(_Cfg(), key) == []


def test_aivpn_network_client_ip_fills_missing_i():
    key = build_aivpn_uri(
        "203.0.113.5",
        8443,
        "c2VydmVyLXB1YmtleQ",
        network={"client_ip": "10.9.0.9", "prefix_len": 24},
    )
    payload = _decode(key)
    assert payload["i"] == "10.9.0.9"
    assert payload["n"]["client_ip"] == "10.9.0.9"
    assert is_valid_aivpn_uri(key)


def test_aivpn_mapping_keeps_network_and_signing_keys():
    key = _key_from_mapping(
        {
            "s": "203.0.113.5:8443",
            "k": "c2VydmVyLXB1YmtleQ",
            "p": "Y2xpZW50LXBzay0wMDE",
            "i": "10.8.0.2",
            "n": {"client_ip": "10.8.0.2", "prefix_len": 24},
            "sk": "c2lnbi1rZXk",
            "mop": "bWFzay1vcC1rZXk",
        }
    )
    payload = _decode(key)
    assert payload["i"] == "10.8.0.2"
    assert payload["n"] == {"client_ip": "10.8.0.2", "prefix_len": 24}
    assert payload["sk"] == "c2lnbi1rZXk"
    assert payload["mop"] == "bWFzay1vcC1rZXk"


def test_aivpn_default_masks_become_separate_profiles():
    profile = _profile(user={"telegram_id": 7, "aivpn_uri": _key()})
    profiles = [o for o in profile["outbounds"] if o.get("type") == "aivpn"]
    assert [item["mask"] for item in profiles] == list(AIVPN_DEFAULT_MASKS)
    assert [item["tag"] for item in profiles] == ["r-aivpn", "r-aivpn-2", "r-aivpn-3"]
    assert all(item["key"] == _key() for item in profiles)
    reserve = next(o for o in profile["outbounds"] if o["tag"] == "reserve-manual")
    assert all(item["tag"] in reserve["outbounds"] for item in profiles)


def test_aivpn_unknown_mask_is_dropped():
    profile = _profile(
        user={"telegram_id": 7, "aivpn_uri": _key()},
        AIVPN_MASKS="auto,not_a_real_mask,telegram_calls_v1",
    )
    profiles = [o for o in profile["outbounds"] if o.get("type") == "aivpn"]
    assert [item["mask"] for item in profiles] == ["auto", "telegram_calls_v1"]
    assert "not_a_real_mask" not in json.dumps(profile)


def test_android_openflux_is_native_and_has_no_socks_stub():
    base = link_converter.encode_openflux(
        {
            "name": "base",
            "transports": [
                {"type": "yandex", "url": "https://docs.example.test/of", "priority": 1}
            ],
            "secret": "0123456789abcdef0123",
            "context": "https://docs.example.test/of",
            "codec": "batched",
        }
    )
    profile = _profile(openflux_link=base)
    out = next(o for o in profile["outbounds"] if o.get("tag") == "2-openflux")
    assert out["type"] == "openflux"
    assert out["transports"][0]["type"] == "yandex"
    assert not [o for o in profile["outbounds"] if o.get("type") == "socks"]
    assert "127.0.0.1" not in json.dumps(profile)
    assert "10808" not in json.dumps(profile)


def test_personal_uuid_replaces_shared_on_both_ru_nodes():
    profile = _profile(user={"telegram_id": 7, "vless_uuid": PERSONAL})
    entry = next(o for o in profile["outbounds"] if o["tag"] == "0-bs-entry")
    exit_node = next(o for o in profile["outbounds"] if o["tag"] == "4-ru-exit")
    assert entry["uuid"] == PERSONAL
    assert exit_node["uuid"] == PERSONAL
    assert entry["uuid"] != SHARED_BS
    assert exit_node["uuid"] != SHARED_RU


async def test_connections_hides_aivpn_for_ios(monkeypatch):
    import db as dbmod
    from app.web.routes import api_v1

    key = _key()

    async def fake_customer(uid):
        return {"telegram_id": uid, "aivpn_uri": key}

    async def fake_connections(uid):
        return {}

    async def fake_init():
        return None

    monkeypatch.setattr(api_v1, "user_id_from_request", lambda request: 7)
    monkeypatch.setattr(dbmod, "get_customer", fake_customer)
    monkeypatch.setattr(dbmod, "get_user_connections", fake_connections)
    monkeypatch.setattr(dbmod, "init_db", fake_init)

    async def call(platform: str) -> dict:
        request = SimpleNamespace(query={"platform": platform})
        response = await api_v1.h_connections(request)
        return json.loads(response.text)

    assert (await call("ios"))["aivpn"] == ""
    assert (await call("android"))["aivpn"] == key
    assert (await call("windows"))["aivpn"] == key
