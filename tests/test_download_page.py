"""Страница /download: без токена не должно быть битых ссылок на /connect/."""

import asyncio

import pytest

from app.web.routes import pages


class _Req:
    """Минимальный Request: странице нужны только cookies сессии."""

    def __init__(self, cookies: dict | None = None) -> None:
        self.cookies = cookies or {}


def _html(token: str, cookies: dict | None = None) -> str:
    response = asyncio.run(pages.download_page(_Req(cookies), token=token))
    return response.body.decode("utf-8")


@pytest.mark.parametrize("token", ["", "   ", "not a token!"])
def test_download_page_without_a_valid_token_has_no_broken_connect_links(token: str) -> None:
    html = _html(token)

    assert 'href="/connect/"' not in html, "пустой /connect/ отдаёт 404"
    assert "__TOKEN__" not in html
    assert "__CONNECT__" not in html


def test_download_page_without_token_sends_to_login() -> None:
    html = _html("")

    assert "Персональный ключ" in html
    connect_links = html.count('href="/"')
    assert connect_links >= 3, "все кнопки подключения должны вести на вход"


def test_download_page_with_token_keeps_the_personal_connect_link() -> None:
    html = _html("abc123def456")

    assert 'href="/connect/abc123def456"' in html
    assert 'href="/sos?token=abc123def456"' in html
    assert 'href="/connect/"' not in html
    assert "abc123def456" in html


def test_download_page_uses_the_token_from_the_site_session(monkeypatch) -> None:
    """Вошедший на сайте пользователь получает личные ссылки без ?token=."""

    async def fake_session(_request):
        return "sessiontoken123"

    monkeypatch.setattr(pages, "_session_sub_token", fake_session)
    html = _html("")

    assert 'href="/connect/sessiontoken123"' in html
    assert 'href="/sos?token=sessiontoken123"' in html


@pytest.mark.parametrize("cookies", [{}, {"ksid": "not-a-session"}])
def test_session_sub_token_ignores_missing_or_foreign_session(cookies) -> None:
    assert asyncio.run(pages._session_sub_token(_Req(cookies))) == ""


def test_session_sub_token_without_request_is_empty() -> None:
    assert asyncio.run(pages._session_sub_token(None)) == ""
