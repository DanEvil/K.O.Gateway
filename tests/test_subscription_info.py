"""The subscription card's header and its "additional information" block."""

import base64
import re

from app.main import _subscription_announce, _subscription_headers


def _decode_announce(value: str) -> str:
    assert value.startswith("base64:")
    payload = value[len("base64:"):]
    payload += "=" * (-len(payload) % 4)
    return base64.urlsafe_b64decode(payload.encode("ascii")).decode("utf-8")


def test_title_is_only_the_brand():
    headers = _subscription_headers("K.O. Gateway", 1801397066)

    assert headers["Profile-Title"] == "K.O. Gateway"


def test_announce_carries_site_expiry_and_devices():
    text = _subscription_announce(
        "https://auth.ko-gateway.ru/", 1801397066, devices_used=2, devices_max=3
    )

    lines = text.splitlines()
    assert lines[0] == "Продлить подписку: https://auth.ko-gateway.ru"
    assert re.fullmatch(r"Подписка активна до \d{2}\.\d{2}\.\d{4}", lines[1])
    assert lines[2] == "Устройства: 2 из 3"


def test_announce_skips_missing_expiry():
    text = _subscription_announce("https://auth.ko-gateway.ru", 0, 0, 3)

    assert "Подписка активна" not in text
    assert "Устройства: 0 из 3" in text


def test_announce_is_base64url_and_round_trips():
    announce = _subscription_announce("https://auth.ko-gateway.ru", 1801397066, 1, 3)
    headers = _subscription_headers(
        "K.O. Gateway",
        1801397066,
        announce=announce,
        site_url="https://auth.ko-gateway.ru",
    )

    assert headers["Profile-Web-Page-Url"] == "https://auth.ko-gateway.ru"
    assert "=" not in headers["Announce"].split(":", 1)[1]
    assert _decode_announce(headers["Announce"]) == announce


def test_device_count_is_capped_for_display():
    text = _subscription_announce("", 0, devices_used=12, devices_max=3)

    assert text == "Устройства: 12 из 3"
