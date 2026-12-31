"""Кнопка Happ на сайте для Windows, Android и iOS."""

from __future__ import annotations

import asyncio
from pathlib import Path

from app.web.routes import subscriptions as subscr

STATIC = Path(__file__).resolve().parent.parent / "app" / "web" / "static"


def _js() -> str:
    return (STATIC / "app.js").read_text(encoding="utf-8")


def test_cabinet_has_happ_button_in_android_branch():
    js = _js()
    block = js.split("if (plat === 'android')", 1)[1].split("} else if (plat === 'ios')", 1)[0]
    assert "deep.happ" in block
    assert "Добавить подписку в Happ" in block


def test_cabinet_has_happ_button_in_windows_branch():
    js = _js()
    block = js.split("} else if (plat === 'windows')", 1)[1].split("} else if (plat === 'macos')", 1)[0]
    assert "deep.happ" in block
    assert "Добавить подписку в Happ" in block


def test_cabinet_keeps_happ_button_in_ios_branch():
    js = _js()
    block = js.split("} else if (plat === 'ios')", 1)[1].split("} else if (plat === 'windows')", 1)[0]
    assert "deep.happ" in block
    assert "Добавить подписку в Happ" in block


async def _connect_page(ua: str, token: str) -> str:
    from aiohttp.test_utils import make_mocked_request

    req = make_mocked_request(
        "GET",
        f"/connect/{token}",
        match_info={"token": token},
        headers={"User-Agent": ua},
    )
    resp = await subscr.handle_connect(req)
    assert resp.status == 200
    return resp.text


def test_connect_page_shows_happ_for_android_windows_ios(monkeypatch):
    async def fake_crypt(url, timeout=3.5):
        return "happ://crypt5/encoded"

    monkeypatch.setattr(subscr, "_happ_crypt_link", fake_crypt)
    for ua, token in (
        ("Mozilla/5.0 (Linux; Android 14; Pixel 8)", "tok-and"),
        ("Mozilla/5.0 (Windows NT 10.0; Win64; x64)", "tok-win"),
        ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)", "tok-ios"),
    ):
        html = asyncio.run(_connect_page(ua, token))
        assert "happ://crypt5/encoded" in html
        assert "Добавить подписку в Happ" in html
