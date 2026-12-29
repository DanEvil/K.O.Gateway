"""vkturnproxy:// link for the iPhone tap path.

Safari refuses ``wdtt://78.17.16.23:56000:56001:9000:pwd:hash`` — the authority
carries ``56000:56001:9000`` as a port, so the URL is invalid and the app never
launches. The page therefore hands iOS the app's own payload form.
"""

import base64
import json

from app.services import sub_generator as sg


RAW = (
    "wdtt://78.17.16.23:56000:56001:9000:CGCv7saXcYbSQwVW:"
    "Zpc1JdlqSMLhcInyz9-J_zQLr748afcv0WGK4-6OPSQ,"
    "OnRVSTub6uad6A5zaLnxCKL-YqRvkowJJWqKmU514EI"
)


def _payload(link: str) -> dict:
    assert link.startswith("vkturnproxy://import?data=")
    data = link.split("data=", 1)[1]
    assert "=" not in data, "padding must be stripped: it is a query value"
    raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8")
    return json.loads(raw)


def test_vkturn_link_carries_first_hash_and_wrap_password():
    payload = _payload(sg.wdtt_vkturnproxy_link(RAW, "K.O. Gateway Bd9Tgr"))

    assert payload["version"] == 1
    assert payload["type"] == "connection"
    settings = payload["settings"]
    assert settings["peerAddress"] == "78.17.16.23:56000"
    assert settings["useWrapA"] is True
    assert settings["wrapAPassword"] == "CGCv7saXcYbSQwVW"
    assert settings["vkLink"] == (
        "https://vk.ru/call/join/Zpc1JdlqSMLhcInyz9-J_zQLr748afcv0WGK4-6OPSQ"
    )
    assert settings["serverName"] == "K.O. Gateway Bd9Tgr"


def test_vkturn_link_accepts_zero_local_port():
    link = RAW.replace(":9000:", ":0:")
    settings = _payload(sg.wdtt_vkturnproxy_link(link))["settings"]
    # local (SOCKS) port is not part of the iOS payload at all
    assert "localPort" not in settings
    assert settings["peerAddress"] == "78.17.16.23:56000"


def test_vkturn_link_rejects_placeholder_hash():
    link = "wdtt://78.17.16.23:56000:56001:9000:CGCv7saXcYbSQwVW:VK_HASH"
    assert sg.wdtt_vkturnproxy_link(link) == ""


def test_vkturn_link_rejects_garbage():
    assert sg.wdtt_vkturnproxy_link("garbage") == ""
    assert sg.wdtt_vkturnproxy_link("https://sub.test/s/tok") == ""
    assert sg.wdtt_vkturnproxy_link("wdtt://1.2.3.4:56000:56001:9000:pw:") == ""


def test_vkturn_link_keeps_fragment_name_without_argument():
    link = sg.wdtt_link_with_name(RAW, "K.O. Gateway 123abc")
    settings = _payload(sg.wdtt_vkturnproxy_link(link))["settings"]
    assert settings["serverName"] == "K.O. Gateway 123abc"


async def test_connect_links_names_server_without_token_suffix(monkeypatch):
    """/connect/{token}/links: сервер в приложении зовётся ровно K.O. Gateway."""
    from aiohttp.test_utils import make_mocked_request
    from app.web.routes import subscriptions as subscr

    async def fake_customer(_token):
        return {"wdtt_password": "pw", "sub_token": "tok"}

    class FakeGen:
        def __init__(self, *args, **kwargs):
            pass

        async def resolve_wdtt_link(self, _customer, platform):
            return {"ios": RAW, "android": "", "windows": ""}[platform]

    monkeypatch.setattr(subscr, "get_customer_by_subscription_token", fake_customer)
    monkeypatch.setattr(sg, "SubGenerator", FakeGen)

    req = make_mocked_request(
        "GET", "/connect/tok/links", match_info={"token": "tok"}
    )
    resp = await subscr.handle_connect_links(req)
    assert resp.status == 200

    payload = json.loads(resp.text)
    settings = _payload(payload["wdtt_ios_deep"])["settings"]
    assert settings["serverName"] == "K.O. Gateway"


async def test_connect_payload_ensures_vk_hash_and_drops_stale_cache(monkeypatch):
    import bot as botmod
    from app.web.routes import subscriptions as subscr

    class FakeRedis:
        def __init__(self):
            self.deleted = []

        async def delete(self, *keys):
            self.deleted.extend(keys)
            return len(keys)

    class FakeClient:
        async def close(self):
            pass

    calls = []

    async def fake_get_client(server_id):
        calls.append(("client", server_id))
        return FakeClient()

    async def fake_ensure(client, pwd, server_id=None, target=None):
        calls.append(("ensure", pwd, server_id, target))

    redis = FakeRedis()
    subscr._connect_vk_attempts.clear()
    monkeypatch.setattr(botmod, "get_client", fake_get_client)
    monkeypatch.setattr(botmod, "_ensure_vk_hash", fake_ensure)
    monkeypatch.setattr(botmod, "redis_client", redis, raising=False)
    monkeypatch.setattr(subscr.config, "WDTT_VK_HASH", "")

    customer = {
        "telegram_id": 42,
        "wdtt_password": "pw",
        "server_id": 7,
        "sub_token": "tok",
    }
    ok = await subscr._ensure_connect_vk_hash(customer)
    assert ok is True
    assert calls == [("client", 7), ("ensure", "pw", 7, 1)]
    assert set(redis.deleted) == {
        "wdtt:link:ios:pw",
        "wdtt:link:android:pw",
        "wdtt:link:windows:pw",
    }
    # Повторный запрос в окне cooldown не дёргает панель/VK.
    assert await subscr._ensure_connect_vk_hash(customer) is False
    assert len(calls) == 2


async def test_build_connect_payload_ensures_hash_before_ios_deep(monkeypatch):
    from app.web.routes import subscriptions as subscr

    ensured = []
    state = {"ready": False}

    async def fake_customer(_token):
        return {"telegram_id": 42, "wdtt_password": "pw", "server_id": 7, "sub_token": "tok"}

    async def fake_ensure(customer):
        ensured.append(customer["telegram_id"])
        state["ready"] = True
        return True

    class FakeGen:
        def __init__(self, *args, **kwargs):
            pass

        async def resolve_wdtt_link(self, _customer, platform):
            if not state["ready"]:
                return {"ios": "wdtt://h:56000:56001:9000:pw:VK_HASH", "android": "", "windows": ""}[platform]
            return {"ios": RAW, "android": "", "windows": ""}[platform]

    monkeypatch.setattr(subscr, "get_customer_by_subscription_token", fake_customer)
    monkeypatch.setattr(subscr, "_ensure_connect_vk_hash", fake_ensure)
    monkeypatch.setattr(subscr, "_happ_crypt_link", lambda *a, **k: _async_value(""))
    monkeypatch.setattr(sg, "SubGenerator", FakeGen)

    payload = await subscr.build_connect_payload("tok", "https://sub.example.test", include_happ=False)
    assert ensured == [42]
    assert payload["wdtt_ios_deep"].startswith("vkturnproxy://import?data=")


async def _async_value(value):
    return value
