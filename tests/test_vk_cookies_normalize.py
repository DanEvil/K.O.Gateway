"""Cookies для панели: строка заголовка нормализуется в JSON-массив."""

import json

from app.services.node_manager import _vk_cookies_json


def test_header_string_becomes_json_list():
    raw = "remixsid=abc; p=def%3D; empty=; broken"
    out = json.loads(_vk_cookies_json(raw))
    assert out == [
        {"name": "remixsid", "value": "abc"},
        {"name": "p", "value": "def%3D"},
        {"name": "empty", "value": ""},
    ]


def test_json_array_is_passed_through():
    raw = '[{"name": "remixsid", "value": "abc"}]'
    assert _vk_cookies_json(raw) == raw


def test_blank_input_stays_blank():
    assert _vk_cookies_json("   ") == ""
