"""MRTT-профиль отдаётся только с серверным TURN-доступом.

Без ``MRTT_SERVER_ACCESS`` клиент MRTT требует привязанный аккаунт VK/MAX на
устройстве и падает при старте туннеля
(``MRTT stopped before becoming ready``). Поэтому профиль не должен попадать
в подписку без ``pin``/``dns``/``dk``.
"""

import json

from app.services import sub_generator as sg


class _Cfg:
    def __init__(self, **values):
        self._values = values

    def __getattr__(self, name):
        return self._values.get(name, "")


def _base_cfg(**extra):
    values = {
        "MRTT_ENABLED": True,
        "MRTT_LISTEN": "0.0.0.0:57000",
        "MRTT_PUBLIC_HOST": "78.17.16.23",
        "MRTT_PASSWORD": "secret-password",
        "MRTT_LINK_PREFIX": "mrtt://",
        "MRTT_SERVER_ACCESS": "",
    }
    values.update(extra)
    return _Cfg(**values)


def test_mrtt_hidden_without_server_access():
    assert sg._mrtt_outbound(_base_cfg()) is None


def test_mrtt_exposed_without_server_access_in_client_account_mode():
    outbound = sg._mrtt_outbound(_base_cfg(MRTT_CLIENT_ACCOUNT=True))
    assert outbound is not None
    assert outbound["type"] == "mrtt"
    assert "server_access" not in outbound
    assert outbound["provider"] == "vk"


def test_mrtt_hidden_when_server_access_is_broken_json():
    assert sg._mrtt_outbound(_base_cfg(MRTT_SERVER_ACCESS="{not json")) is None


def test_mrtt_hidden_when_server_access_lacks_pin():
    incomplete = json.dumps({"dns": "mdtt.example.test", "dk": "0123456789abcdef"})
    assert sg._mrtt_outbound(_base_cfg(MRTT_SERVER_ACCESS=incomplete)) is None


def test_mrtt_hidden_when_only_one_of_dns_dk_is_set():
    incomplete = json.dumps({"pin": "sha256/" + "A" * 43, "dns": "mdtt.example.test"})
    assert sg._mrtt_outbound(_base_cfg(MRTT_SERVER_ACCESS=incomplete)) is None


def test_mrtt_exposed_with_pin_only():
    access = {"provider": "vk", "pin": "sha256/" + "A" * 43}
    outbound = sg._mrtt_outbound(_base_cfg(MRTT_SERVER_ACCESS=json.dumps(access)))
    assert outbound is not None
    assert json.loads(outbound["server_access"]) == access


def test_mrtt_exposed_with_full_server_access():
    access = {
        "provider": "vk",
        "pin": "sha256/" + "A" * 43,
        "dns": "mdtt.example.test",
        "dk": "0123456789abcdef",
    }
    outbound = sg._mrtt_outbound(_base_cfg(MRTT_SERVER_ACCESS=json.dumps(access)))
    assert outbound is not None
    assert outbound["type"] == "mrtt"
    assert outbound["tag"] == "0-mrtt"
    assert outbound["provider"] == "vk"
    assert json.loads(outbound["server_access"]) == access


def test_mrtt_outbound_has_default_workers_100():
    access = {"provider": "vk", "pin": "sha256/" + "A" * 43}
    outbound = sg._mrtt_outbound(_base_cfg(MRTT_SERVER_ACCESS=json.dumps(access)))
    assert outbound is not None
    assert outbound["workers"] == 100


def test_mrtt_outbound_workers_respect_config_and_clamp():
    access = {"provider": "vk", "pin": "sha256/" + "A" * 43}
    cases = {
        37: 37,
        1: 1,
        100: 100,
        500: 100,
        0: 1,
        -5: 1,
        "bad": 100,
        None: 100,
        "": 100,
    }
    for raw, expected in cases.items():
        outbound = sg._mrtt_outbound(
            _base_cfg(MRTT_SERVER_ACCESS=json.dumps(access), MRTT_WORKERS=raw)
        )
        assert outbound is not None
        assert outbound["workers"] == expected


def test_mrtt_disabled_by_env_flag():
    cfg = _base_cfg(MRTT_ENABLED=False, MRTT_SERVER_ACCESS=json.dumps({
        "pin": "sha256/" + "A" * 43,
        "dns": "mdtt.example.test",
        "dk": "0123456789abcdef",
    }))
    assert sg._mrtt_outbound(cfg) is None


def test_android_profile_without_server_access_has_no_mrtt():
    profile = json.loads(
        sg.build_smart_subscription(
            "android",
            "K.O. Gateway",
            cfg=_base_cfg(
                VLESS_ENABLED=True,
                VLESS_SERVER="vpn.example.test",
                VLESS_PORT=443,
                VLESS_UUID="00000000-0000-4000-8000-000000000001",
                VLESS_SECURITY="reality",
                VLESS_PROTOCOL="tcp",
                VLESS_TLS=True,
                VLESS_SNI="ya.ru",
                VLESS_FINGERPRINT="chrome",
                VLESS_PUBLIC_KEY="548I0GTHLzkd0NomvWWUKwIHTJPm3BIOi2gPjJRbS2A",
                VLESS_SHORT_ID="deadbeef",
                VLESS_FLOW="xtls-rprx-vision",
                VLESS_PER_USER=False,
                VLESS_XHTTP_ENABLED=False,
                EXTRA_SINGBOX_OUTBOUNDS="",
                SUB_URLTEST_URL="",
                BRAND_NAME="K.O. Gateway",
            ),
            wdtt_link="wdtt://9.9.9.9:56000:56001:9000:pw:h1",
        )
    )
    assert not any(ob.get("type") == "mrtt" for ob in profile["outbounds"])
