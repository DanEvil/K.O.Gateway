"""RU exit link builder: default off, valid Reality link when configured."""

from app.core import config
from app.services import vless_links

RU_VALUES = {
    "RU_EXIT_ENABLED": True,
    "RU_EXIT_HOST": "ru.example.test",
    "RU_EXIT_PORT": 443,
    "RU_EXIT_UUID": "00000000-0000-4000-8000-000000000002",
    "RU_EXIT_PUBLIC_KEY": "548I0GTHLzkd0NomvWWUKwIHTJPm3BIOi2gPjJRbS2A",
    "RU_EXIT_SHORT_ID": "cafebabe",
    "RU_EXIT_SNI": "ya.ru",
    "RU_EXIT_FLOW": "xtls-rprx-vision",
    "RU_EXIT_REMARK": "Россия",
}


def test_ru_exit_link_disabled(monkeypatch):
    monkeypatch.setattr(config, "RU_EXIT_ENABLED", False)
    assert vless_links.build_ru_exit_link() is None


def test_ru_exit_link_missing_key(monkeypatch):
    monkeypatch.setattr(config, "RU_EXIT_ENABLED", True)
    monkeypatch.setattr(config, "RU_EXIT_HOST", "ru.example.test")
    monkeypatch.setattr(config, "RU_EXIT_UUID", "00000000-0000-4000-8000-000000000002")
    monkeypatch.setattr(config, "RU_EXIT_PUBLIC_KEY", "")
    assert vless_links.build_ru_exit_link() is None


def test_ru_exit_link_renders_reality(monkeypatch):
    for name, value in RU_VALUES.items():
        monkeypatch.setattr(config, name, value)
    link = vless_links.build_ru_exit_link()
    assert link is not None
    assert link.startswith("vless://00000000-0000-4000-8000-000000000002@ru.example.test:443?")
    for part in ("encryption=none", "type=tcp", "security=reality", "pbk=", "sid=cafebabe",
                 "sni=ya.ru", "flow=xtls-rprx-vision", "headerType=none"):
        assert part in link
    assert "%D0%A0%D0%BE%D1%81%D1%81%D0%B8%D1%8F" in link  # remark "Россия"
