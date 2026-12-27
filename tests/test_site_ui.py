"""Сайт: продление красным, шаринг сайта в рефералке, честные подписи клиентов."""

from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "app" / "web" / "static"


def _js() -> str:
    return (STATIC / "app.js").read_text(encoding="utf-8")


def _css() -> str:
    return (STATIC / "style.css").read_text(encoding="utf-8")


def test_renew_buttons_are_red_and_marked():
    js = _js()
    css = _css()
    assert 'class="btn sm renew"' in js
    assert ">Продлить</a>" in js
    assert ".plan-row .btn.sm.renew" in css
    block = css.split(".plan-row .btn.sm.renew", 1)[1].split("}", 1)[0]
    assert "#ef2d3a" in block or "var(--btn" in block
    assert "color: #fff" in block


def test_referral_shares_site_not_only_bot():
    js = _js()
    assert "ref_link" in js
    assert 'data-share="${esc(refLink)}"' in js
    assert "Поделиться сайтом" in js
    assert "navigator.share" in js


def test_client_cards_have_plain_labels():
    js = _js()
    assert '<span>iPhone / iPad</span><span class="app-sub">WDTT</span>' in js
    assert '<span>Android</span><span class="app-sub">K.O. Gateway (.apk)</span>' in js
    assert '<span>Android TV</span><span class="app-sub">K.O. Gateway (.apk, 32-бит)</span>' in js
    assert '<span>Windows</span><span class="app-sub">K.O. Gateway (.exe)</span>' in js
    # На iOS только WDTT/VK Turn Proxy — Happ из кабинета убран.
    assert "Happ" not in js
    assert "deep.happ" not in js
    assert "deep.ios" in js


def test_referral_api_returns_site_link():
    src = (
        Path(__file__).resolve().parent.parent / "app" / "web" / "routes" / "api_client.py"
    ).read_text(encoding="utf-8")
    assert 'site_link = f"{site_base}/r/{code}"' in src
    assert '"link": site_link' in src or "'link': site_link" in src
