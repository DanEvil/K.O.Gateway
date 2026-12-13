"""Автопроверка российского CDN: 3 сбоя -> статус "0" и исключение маршрута."""

import json

from app.core import config
from app.services import sub_generator as sg
from app.workers import health_checker

CDN_HOST = "cdn.example.test"
CDN_PATH = "/cdn-stream-v1"
CDN_UUID = "22222222-2222-4222-8222-222222222222"
NL_PUBLIC_KEY = "548I0GTHLzkd0NomvWWUKwIHTJPm3BIOi2gPjJRbS2A"


class FakeRedis:
    def __init__(self):
        self.values = {}

    async def get(self, key):
        return self.values.get(key)

    async def set(self, key, value, ex=None):
        self.values[key] = value
        return True

    async def delete(self, *keys):
        for key in keys:
            self.values.pop(key, None)
        return True

    async def incr(self, key):
        self.values[key] = int(self.values.get(key, 0)) + 1
        return self.values[key]

    async def expire(self, key, ttl):
        return True

    async def smembers(self, key):
        return set(self.values.get(key) or ())


class FakeNotifier:
    def __init__(self):
        self.alerts = []

    async def send_alert(self, text, **kwargs):
        self.alerts.append(text)
        return True


class _Response:
    def __init__(self, status_code):
        self.status_code = status_code


class _Client:
    """httpx.AsyncClient-заглушка: возвращает заданный статус и запоминает запрос."""

    status_code = 503
    requests = []
    last_kwargs = {}

    def __init__(self, **kwargs):
        type(self).last_kwargs = kwargs

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def get(self, url, headers=None):
        type(self).requests.append({"url": url, "headers": headers})
        return _Response(type(self).status_code)


def _cfg(**values):
    data = {
        "VLESS_ENABLED": True,
        "VLESS_SERVER": "vpn.example.test",
        "VLESS_PORT": 443,
        "VLESS_UUID": CDN_UUID,
        "VLESS_PUBLIC_KEY": NL_PUBLIC_KEY,
        "VLESS_SHORT_ID": "deadbeef",
        "VLESS_SNI": "ya.ru",
        "VLESS_XHTTP_ENABLED": False,
        "CDN_XHTTP_ENABLED": True,
        "CDN_HOST": CDN_HOST,
        "CDN_WS_PATH": CDN_PATH,
    }
    data.update(values)
    return type("C", (), {k: v for k, v in data.items()})()


def _cdn_tags(profile):
    return [
        item["tag"]
        for item in profile["outbounds"]
        if item.get("tag") == "0-ru-cdn-fast"
    ]


def test_cdn_three_failures_flip_status_and_alert_once(monkeypatch):
    redis = FakeRedis()
    notifier = FakeNotifier()
    _Client.status_code = 503
    _Client.requests = []
    monkeypatch.setattr(config, "CDN_HOST", CDN_HOST)
    monkeypatch.setattr(config, "CDN_WS_PATH", CDN_PATH)
    monkeypatch.setattr(health_checker.httpx, "AsyncClient", _Client)

    first = asyncio_run(health_checker.check_cdn_gateway(redis, notifier))
    second = asyncio_run(health_checker.check_cdn_gateway(redis, notifier))
    assert first["status"] == "degraded"
    assert second["status"] == "degraded"
    assert redis.values.get("health:cdn:status") is None

    third = asyncio_run(health_checker.check_cdn_gateway(redis, notifier))
    assert third["fails"] == 3
    assert redis.values["health:cdn:status"] == "0"
    assert len(notifier.alerts) == 1

    fourth = asyncio_run(health_checker.check_cdn_gateway(redis, notifier))
    assert fourth["fails"] == 4
    assert redis.values["health:cdn:status"] == "0"
    assert len(notifier.alerts) == 1, "уведомление должно быть одноразовым"

    request = _Client.requests[0]
    assert request["url"] == f"https://{CDN_HOST}{CDN_PATH}"
    assert request["headers"]["Upgrade"] == "websocket"
    assert request["headers"]["Connection"] == "Upgrade"
    assert request["headers"]["Sec-WebSocket-Version"] == "13"
    assert request["headers"]["Sec-WebSocket-Key"]
    assert _Client.last_kwargs == {"timeout": health_checker.CDN_TIMEOUT, "follow_redirects": False}


def test_cdn_status_400_is_alive_and_resets_failures(monkeypatch):
    redis = FakeRedis()
    notifier = FakeNotifier()
    redis.values["health:cdn:fails"] = 2
    _Client.status_code = 400
    _Client.requests = []
    monkeypatch.setattr(config, "CDN_HOST", CDN_HOST)
    monkeypatch.setattr(config, "CDN_WS_PATH", CDN_PATH)
    monkeypatch.setattr(health_checker.httpx, "AsyncClient", _Client)

    result = asyncio_run(health_checker.check_cdn_gateway(redis, notifier))
    assert result["status"] == "online"
    assert result["code"] == 400
    assert redis.values["health:cdn:status"] == "1"
    assert "health:cdn:fails" not in redis.values
    assert notifier.alerts == []


def test_cdn_skipped_without_host(monkeypatch):
    monkeypatch.setattr(config, "CDN_HOST", "")
    result = asyncio_run(health_checker.check_cdn_gateway(FakeRedis(), FakeNotifier()))
    assert result["status"] == "skipped"


def test_down_cdn_is_excluded_from_subscription(monkeypatch):
    redis = FakeRedis()
    redis.values["health:cdn:status"] = "0"
    sub = sg.SubGenerator(redis)
    excluded = asyncio_run(sub.disabled_protocols())
    assert "cdn" in excluded

    profile = json.loads(sg.build_smart_subscription(
        "android", "K.O.", cfg=_cfg(), excluded=excluded
    ))
    assert _cdn_tags(profile) == []
    auto = next(item for item in profile["outbounds"] if item["tag"] == "auto-select")
    assert "0-ru-cdn-fast" not in auto["outbounds"]


def test_healthy_cdn_is_back_in_subscription(monkeypatch):
    redis = FakeRedis()
    redis.values["health:cdn:status"] = "1"
    sub = sg.SubGenerator(redis)
    excluded = asyncio_run(sub.disabled_protocols())
    assert "cdn" not in excluded

    profile = json.loads(sg.build_smart_subscription(
        "android", "K.O.", cfg=_cfg(), excluded=excluded
    ))
    assert _cdn_tags(profile) == ["0-ru-cdn-fast"]
    auto = next(item for item in profile["outbounds"] if item["tag"] == "auto-select")
    assert auto["outbounds"][0] == "0-ru-cdn-fast"


def asyncio_run(coro):
    import asyncio

    return asyncio.run(coro)
