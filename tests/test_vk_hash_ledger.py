"""Выдача VK-хешей: журнал vk_issued не даёт выпускать дубли."""

import pytest

import bot


class FakeClient:
    def __init__(self, panel_hash=""):
        self.panel_hash = panel_hash
        self.updates = []

    async def get_user_info(self, pwd):
        return {"vk_hash": self.panel_hash, "expires_at": 0, "total_gb": 0, "max_devices": 1}

    async def update_user(self, **kwargs):
        self.updates.append(kwargs)
        self.panel_hash = kwargs.get("vk_hash", self.panel_hash)

    @staticmethod
    def _clean_hash_pieces(value):
        return [p.strip() for p in str(value).split(",") if p.strip() and p.strip().upper() != "VK_HASH"]


@pytest.fixture
def no_global_hash(monkeypatch):
    monkeypatch.setattr(bot.config, "WDTT_VK_HASH", "", raising=False)


def test_hash_pieces_dedupes_and_splits():
    merged = bot._hash_pieces("a,b", ["b", "c,d"], None, "VK_HASH")
    assert merged == ["a", "b", "c", "d"]


async def test_ledger_full_means_no_new_calls(monkeypatch, no_global_hash):
    client = FakeClient(panel_hash="")
    calls = []

    async def fake_ledger(pwd):
        return ["h1", "h2", "h3", "h4"]

    async def fake_create(*args, **kwargs):
        calls.append(args)
        return "h5"

    monkeypatch.setattr(bot, "_ledger_hash_pieces", fake_ledger)
    monkeypatch.setattr(bot, "_create_vk_hash_rotated", fake_create)

    await bot._ensure_vk_hash(client, "secret", server_id=1)

    assert calls == []
    assert client.updates == []


async def test_panel_and_ledger_are_merged(monkeypatch, no_global_hash):
    client = FakeClient(panel_hash="h1,h2")
    created = []

    async def fake_ledger(pwd):
        return ["h2", "h3"]

    async def fake_create(*args, **kwargs):
        created.append("made")
        return "h4"

    monkeypatch.setattr(bot, "_ledger_hash_pieces", fake_ledger)
    monkeypatch.setattr(bot, "_create_vk_hash_rotated", fake_create)

    await bot._ensure_vk_hash(client, "secret", server_id=1)

    assert created == ["made"], "не хватало одного хеша"
    assert client.updates and client.updates[0]["vk_hash"] == "h1,h2,h3,h4"


async def test_missing_pieces_are_created(monkeypatch, no_global_hash):
    client = FakeClient(panel_hash="a")
    created = []

    async def fake_ledger(pwd):
        return []

    async def fake_create(*args, **kwargs):
        created.append("made")
        return "b"

    monkeypatch.setattr(bot, "_ledger_hash_pieces", fake_ledger)
    monkeypatch.setattr(bot, "_create_vk_hash_rotated", fake_create)

    await bot._ensure_vk_hash(client, "secret", server_id=1)

    assert len(created) == 3
    assert client.updates[0]["vk_hash"] == "a,b"
