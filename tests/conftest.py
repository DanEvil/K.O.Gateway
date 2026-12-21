"""Общие фикстуры тестов.

Внешний API шифрования Happ (crypto.happ.su) в unit-тестах не дёргаем:
по умолчанию считаем его недоступным (пустая ссылка). Тесты успешного
сценария подменяют ``_happ_crypt_link`` явно.
"""

import pytest


@pytest.fixture(autouse=True)
def _happ_crypt_offline(monkeypatch):
    from app.web.routes import subscriptions as subscr

    async def _unavailable(sub_url: str, timeout: float = 3.5) -> str:
        return ""

    monkeypatch.setattr(subscr, "_happ_crypt_link", _unavailable)
