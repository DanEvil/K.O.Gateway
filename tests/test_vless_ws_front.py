"""VLESS+WebSocket через веб-узел: вход, который переживает блокировку IP ноды."""

import json

import pytest

from app.services import sub_generator as sg

CFG = {
    "VLESS_ENABLED": True,
    "VLESS_SERVER": "78.17.16.23",
    "VLESS_PORT": 444,
    "VLESS_UUID": "00000000-0000-4000-8000-000000000001",
    "VLESS_SECURITY": "reality",
    "VLESS_PROTOCOL": "tcp",
    "VLESS_SNI": "ya.ru",
    "VLESS_FINGERPRINT": "chrome",
    "VLESS_PUBLIC_KEY": "548I0GTHLzkd0NomvWWUKwIHTJPm3BIOi2gPjJRbS2A",
    "VLESS_SHORT_ID": "deadbeef",
    "VLESS_FLOW": "xtls-rprx-vision",
    "VLESS_PER_USER": False,
    "VLESS_XHTTP_ENABLED": True,
    "VLESS_XHTTP_HOST": "sub.ko-gateway.ru",
    "VLESS_XHTTP_PORT": 443,
    "VLESS_XHTTP_PATH": "/xhttp",
    "VLESS_XHTTP_OF_UUID": "00000000-0000-4000-8000-000000000002",
    "VLESS_WS_PATH": "/ws",
    "EXTRA_SINGBOX_OUTBOUNDS": "",
    "SUB_URLTEST_URL": "",
    "BRAND_NAME": "K.O. Gateway",
}


class _Cfg:
    def __getattr__(self, name):
        return CFG.get(name, "")


@pytest.mark.parametrize(
    ("platform", "tag"),
    [("android", "3-vless-ws-front"), ("ios", "2-vless-ws-front"), ("windows", "2-vless-ws-front")],
)
def test_ws_front_outbound_shape(platform: str, tag: str) -> None:
    profile = json.loads(sg.build_smart_subscription(platform, "K.O. Gateway", cfg=_Cfg()))
    outbound = next(o for o in profile["outbounds"] if o["tag"] == tag)

    assert outbound["type"] == "vless"
    assert outbound["server"] == "sub.ko-gateway.ru"
    assert outbound["server_port"] == 443
    assert outbound["uuid"] == "00000000-0000-4000-8000-000000000002"
    assert outbound["transport"]["type"] == "ws"
    assert outbound["transport"]["path"] == "/ws"
    assert outbound["transport"]["headers"]["Host"] == "sub.ko-gateway.ru"
    assert outbound["tls"]["enabled"] is True
    assert outbound["tls"]["server_name"] == "sub.ko-gateway.ru"
    # h2mux поверх WebSocket sing-box не поднимает — мультиплексирование
    # этому входу не нужно и только ломает соединение.
    assert "multiplex" not in outbound


def test_ws_front_is_in_profile_without_urltest() -> None:
    profile = json.loads(sg.build_smart_subscription("android", "K.O. Gateway", cfg=_Cfg()))
    tags = [o.get("tag") for o in profile["outbounds"]]

    assert "3-vless-ws-front" in tags
    assert not any(o["type"] == "urltest" for o in profile["outbounds"])


def test_ws_front_can_be_disabled_by_flag() -> None:
    cfg = dict(CFG, VLESS_WS_FRONT_ENABLED=False)
    profile = json.loads(
        sg.build_smart_subscription("android", "K.O. Gateway", cfg=type("C", (), cfg)())
    )

    assert not any(o.get("tag") == "3-vless-ws-front" for o in profile["outbounds"])
