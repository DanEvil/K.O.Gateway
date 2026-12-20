"""Mieru-outbound в Android-подписке Rawline.

Нативный тип ``mieru`` понимает только RawlineCore (Android): stock sing-box
падает на неизвестном outbound, поэтому ``_stock_outbound_text`` вырезает его
перед ``sing-box check``. iOS/Windows профиль Mieru не получают.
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
        "MIERU_ENABLED": True,
        "MIERU_PUBLIC_HOST": "78.17.16.23",
        "MIERU_PORT": 29100,
        "MIERU_PORTS": "",
        "MIERU_USERNAME": "kogateway",
        "MIERU_PASSWORD": "secret-password",
        "MIERU_TRANSPORT": "TCP",
        "MIERU_MULTIPLEXING": "",
        "MIERU_TRAFFIC_PATTERN": "",
    }
    values.update(extra)
    return _Cfg(**values)


def _profile_cfg(**extra):
    values = {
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
    values.update(_base_cfg(**extra)._values)
    return _Cfg(**values)


def _profile(platform: str, cfg):
    return json.loads(
        sg.build_smart_subscription(
            platform,
            "K.O. Gateway",
            cfg=cfg,
            wdtt_link="wdtt://9.9.9.9:56000:56001:9000:pw:h1",
        )
    )


def test_mieru_disabled_by_default():
    assert sg._mieru_outbound(_base_cfg(MIERU_ENABLED=False)) is None


def test_mieru_hidden_without_username_or_password():
    assert sg._mieru_outbound(_base_cfg(MIERU_USERNAME="")) is None
    assert sg._mieru_outbound(_base_cfg(MIERU_PASSWORD="")) is None


def test_mieru_hidden_without_public_host_or_bad_host():
    for host in ("", "0.0.0.0", "::", "[::]", "bad host"):
        assert sg._mieru_outbound(_base_cfg(MIERU_PUBLIC_HOST=host)) is None


def test_mieru_hidden_with_bad_port():
    for port in (0, -1, 65536, "bad"):
        assert sg._mieru_outbound(_base_cfg(MIERU_PORT=port)) is None


def test_mieru_valid_fields_and_tag():
    outbound = sg._mieru_outbound(_base_cfg())
    assert outbound is not None
    assert outbound["type"] == "mieru"
    assert outbound["tag"] == "0-mieru"
    assert outbound["server"] == "78.17.16.23"
    assert outbound["server_port"] == 29100
    assert outbound["transport"] == "TCP"
    assert outbound["username"] == "kogateway"
    assert outbound["password"] == "secret-password"
    assert "server_ports" not in outbound
    assert "multiplexing" not in outbound
    assert "traffic_pattern" not in outbound


def test_mieru_transport_normalized_and_validated():
    assert sg._mieru_outbound(_base_cfg(MIERU_TRANSPORT="udp"))["transport"] == "UDP"
    assert sg._mieru_outbound(_base_cfg(MIERU_TRANSPORT=""))["transport"] == "TCP"
    assert sg._mieru_outbound(_base_cfg(MIERU_TRANSPORT="QUIC")) is None


def test_mieru_server_ports_are_dash_ranges():
    outbound = sg._mieru_outbound(
        _base_cfg(MIERU_PORTS="29100-29110, 29111 ,29100-29110,bad,29120-29100,70000")
    )
    assert outbound["server_port"] == 29100
    assert outbound["server_ports"] == ["29100-29110", "29111-29111"]


def test_mieru_multiplexing_optional_and_validated():
    low = sg._mieru_outbound(_base_cfg(MIERU_MULTIPLEXING="multiplexing_low"))
    assert low["multiplexing"] == "MULTIPLEXING_LOW"
    default = sg._mieru_outbound(_base_cfg(MIERU_MULTIPLEXING="MULTIPLEXING_DEFAULT"))
    assert default["multiplexing"] == "MULTIPLEXING_DEFAULT"
    invalid = sg._mieru_outbound(_base_cfg(MIERU_MULTIPLEXING="MULTIPLEXING_TURBO"))
    assert "multiplexing" not in invalid


def test_mieru_traffic_pattern_padding_and_validation():
    unpadded = "CCoQARoECAEQCiI"
    outbound = sg._mieru_outbound(_base_cfg(MIERU_TRAFFIC_PATTERN=unpadded))
    assert outbound["traffic_pattern"] == unpadded + "="
    assert len(outbound["traffic_pattern"]) % 4 == 0
    invalid = sg._mieru_outbound(_base_cfg(MIERU_TRAFFIC_PATTERN="not base64!!"))
    assert "traffic_pattern" not in invalid


def test_mieru_only_in_android_profile():
    for platform in ("android", "ios", "windows"):
        profile = _profile(platform, _profile_cfg())
        types = [ob.get("type") for ob in profile["outbounds"]]
        if platform == "android":
            assert "mieru" in types
            mieru = next(ob for ob in profile["outbounds"] if ob.get("type") == "mieru")
            assert mieru["tag"] == "0-mieru"
            auto = next(ob for ob in profile["outbounds"] if ob["tag"] == "auto-select")
            assert "0-mieru" in auto["outbounds"]
        else:
            assert "mieru" not in types


def test_mieru_excluded_when_protocol_disabled():
    profile = _profile("android", _profile_cfg())
    assert any(ob.get("type") == "mieru" for ob in profile["outbounds"])
    excluded_profile = json.loads(
        sg.build_smart_subscription(
            "android",
            "K.O. Gateway",
            cfg=_profile_cfg(),
            excluded={"mieru"},
        )
    )
    assert not any(ob.get("type") == "mieru" for ob in excluded_profile["outbounds"])


def test_mieru_pruned_for_singbox_check():
    profile = _profile("android", _profile_cfg())
    text = json.dumps(profile, ensure_ascii=False, separators=(",", ":"))
    stock = json.loads(sg._stock_outbound_text(text))
    assert not any(ob.get("type") == "mieru" for ob in stock["outbounds"])
    auto = next(ob for ob in stock["outbounds"] if ob["tag"] == "auto-select")
    assert "0-mieru" not in auto["outbounds"]
    assert auto["outbounds"]


def test_config_validate_reports_missing_mieru(monkeypatch):
    from app.core import config

    monkeypatch.setattr(config, "MIERU_ENABLED", True)
    monkeypatch.setattr(config, "MIERU_PUBLIC_HOST", "")
    monkeypatch.setattr(config, "MIERU_PORT", 0)
    monkeypatch.setattr(config, "MIERU_TRANSPORT", "QUIC")
    monkeypatch.setattr(config, "MIERU_USERNAME", "")
    monkeypatch.setattr(config, "MIERU_PASSWORD", "")
    errors = config.validate()
    assert any("MIERU_PUBLIC_HOST" in item for item in errors)
    assert any("MIERU_PORT" in item for item in errors)
    assert any("MIERU_TRANSPORT" in item for item in errors)
    assert any("MIERU_USERNAME" in item for item in errors)
    assert any("MIERU_PASSWORD" in item for item in errors)
