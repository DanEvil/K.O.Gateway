"""MRTT без живого супервайзера не попадает в подписку и отключается health-checker'ом."""

from __future__ import annotations

import json

from app.core import config
from app.services import sub_generator as sg
from app.workers import health_checker as hc


class _Redis:
    def __init__(self):
        self.values = {}
        self.sets = {}

    async def get(self, key):
        return self.values.get(key)

    async def set(self, key, value, ex=None):
        self.values[key] = value

    async def setex(self, key, ttl, value):
        self.values[key] = value

    async def delete(self, *keys):
        for key in keys:
            self.values.pop(key, None)

    async def smembers(self, key):
        return set(self.sets.get(key, set()))

    async def sadd(self, key, value):
        self.sets.setdefault(key, set()).add(value)

    async def srem(self, key, value):
        self.sets.setdefault(key, set()).discard(value)

    async def incr(self, key):
        self.values[key] = int(self.values.get(key, 0)) + 1
        return self.values[key]

    async def expire(self, key, ttl):
        return True


class _Response:
    status = 200

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def read(self):
        return b"ok"


class _Session:
    def get(self, url, **kwargs):
        return _Response()


class _Notifier:
    def __init__(self):
        self.alerts = []

    async def send_alert(self, text, **kwargs):
        self.alerts.append(text)
        return True


def _setup_mrtt(monkeypatch):
    monkeypatch.setattr(config, "MRTT_ENABLED", True)
    monkeypatch.setattr(config, "MRTT_PUBLIC_HOST", "mrtt.example.test")
    monkeypatch.setattr(config, "MRTT_PASSWORD", "mrtt-secret")
    monkeypatch.setattr(config, "MRTT_REMOTE_HOST", "")
    monkeypatch.setattr(config, "MRTT_REMOTE_PORT", 56002)
    monkeypatch.setattr(
        config,
        "MRTT_SERVER_ACCESS",
        json.dumps({"provider": "vk", "pin": "sha256/" + "A" * 43}),
    )
    monkeypatch.setattr(config, "BRAND_NAME", "K.O. Gateway")
    monkeypatch.setattr(config, "CLOUD_GATEWAY_HOST", "")
    monkeypatch.setattr(config, "get_active_sub_domain", lambda: "sub.example.test")
    monkeypatch.setattr(sg, "validate_config", lambda text: True)


def _tags(body: str) -> set[str]:
    profile = json.loads(body)
    return {item.get("tag") for item in profile["outbounds"]}


def _auto_tags(body: str) -> list[str]:
    profile = json.loads(body)
    return [
        item["tag"]
        for item in profile["outbounds"]
        if item.get("type") != "selector"
    ]


async def test_missing_mrtt_supervisor_excludes_outbound(monkeypatch):
    _setup_mrtt(monkeypatch)
    redis = _Redis()
    generator = sg.SubGenerator(redis)
    body = await generator.generate(
        "tok", "Android Rawline", {"custom_direct_domains": []}, platform_override="android"
    )
    assert "0-mrtt" not in _tags(body)
    assert "0-mrtt" not in _auto_tags(body)
    assert any(key.startswith("sub:tok:android:") and key.endswith(":mrtt-off") for key in redis.values)


async def test_invalid_and_dead_mrtt_supervisor_exclude_outbound(monkeypatch):
    _setup_mrtt(monkeypatch)
    for raw in ("{not json", json.dumps({"running": False, "last_error": "no binary"})):
        redis = _Redis()
        redis.values["health:mrtt:supervisor"] = raw
        generator = sg.SubGenerator(redis)
        body = await generator.generate(
            "tok", "Android Rawline", {"custom_direct_domains": []}, platform_override="android"
        )
        assert "0-mrtt" not in _tags(body), raw
        assert "0-mrtt" not in _auto_tags(body), raw


async def test_healthy_mrtt_supervisor_keeps_outbound(monkeypatch):
    _setup_mrtt(monkeypatch)
    redis = _Redis()
    redis.values["health:mrtt:supervisor"] = json.dumps({"running": True, "pid": 42})
    generator = sg.SubGenerator(redis)
    body = await generator.generate(
        "tok", "Android Rawline", {"custom_direct_domains": []}, platform_override="android"
    )
    assert "0-mrtt" in _tags(body)
    assert "0-mrtt" in _auto_tags(body)
    assert not any(key.endswith(":mrtt-off") for key in redis.values)


async def test_mrtt_cache_does_not_survive_supervisor_loss(monkeypatch):
    _setup_mrtt(monkeypatch)
    redis = _Redis()
    redis.values["health:mrtt:supervisor"] = json.dumps({"running": True, "pid": 42})
    generator = sg.SubGenerator(redis)
    body_one = await generator.generate(
        "tok", "Android Rawline", {"custom_direct_domains": []}, platform_override="android"
    )
    assert "0-mrtt" in _tags(body_one)

    redis.values["health:mrtt:supervisor"] = json.dumps({"running": False})
    body_two = await generator.generate(
        "tok", "Android Rawline", {"custom_direct_domains": []}, platform_override="android"
    )
    assert "0-mrtt" not in _tags(body_two)


async def test_health_checker_counts_missing_mrtt_supervisor(monkeypatch):
    redis = _Redis()
    checker = hc.HealthChecker(redis, _Notifier())
    checker.session = _Session()
    for _ in range(hc.MAX_FAILURES):
        result = await checker.check_protocol("1", "mrtt")
        assert result["status"] == "down"
    assert "mrtt" in redis.sets["protocols:disabled"]
    assert int(redis.values["proto_failures:1:mrtt"]) == hc.MAX_FAILURES
    assert checker.tg_notifier.alerts


async def test_health_checker_counts_invalid_and_stopped_mrtt(monkeypatch):
    for raw in ("{bad", json.dumps({"running": False, "last_error": "process exited"})):
        redis = _Redis()
        redis.values["health:mrtt:supervisor"] = raw
        checker = hc.HealthChecker(redis, _Notifier())
        checker.session = _Session()
        result = await checker.check_protocol("1", "mrtt")
        assert result["status"] == "down"
        assert int(redis.values["proto_failures:1:mrtt"]) == 1


async def test_health_checker_healthy_mrtt_clears_failures(monkeypatch):
    redis = _Redis()
    redis.values["health:mrtt:supervisor"] = json.dumps({"running": True, "pid": 7})
    redis.sets["protocols:disabled"] = {"mrtt"}
    redis.values["proto_failures:1:mrtt"] = 2
    checker = hc.HealthChecker(redis, _Notifier())
    checker.session = _Session()
    result = await checker.check_protocol("1", "mrtt")
    assert result["status"] == "online"
    assert "mrtt" not in redis.sets["protocols:disabled"]
    assert "proto_failures:1:mrtt" not in redis.values


async def test_remote_mrtt_probe_keeps_outbound(monkeypatch):
    from app.services.mrtt_supervisor import MRTTSupervisor

    _setup_mrtt(monkeypatch)
    monkeypatch.setattr(config, "MRTT_REMOTE_HOST", "78.17.16.23")
    redis = _Redis()
    redis.sets["protocols:disabled"] = {"mrtt"}
    supervisor = MRTTSupervisor(redis)

    async def reachable():
        return True, ""

    monkeypatch.setattr(supervisor, "_remote_reachable", reachable)
    payload = await supervisor._refresh_remote_status()
    assert payload["running"] is True
    state = json.loads(redis.values["health:mrtt:supervisor"])
    assert state["running"] is True
    assert state["mode"] == "remote"
    assert "mrtt" not in redis.sets["protocols:disabled"]

    generator = sg.SubGenerator(redis)
    body = await generator.generate(
        "tok", "Android Rawline", {"custom_direct_domains": []}, platform_override="android"
    )
    assert "0-mrtt" in _tags(body)
    assert "0-mrtt" in _auto_tags(body)


async def test_remote_mrtt_probe_down_excludes_outbound_and_marks_health(monkeypatch):
    from app.services.mrtt_supervisor import MRTTSupervisor

    _setup_mrtt(monkeypatch)
    monkeypatch.setattr(config, "MRTT_REMOTE_HOST", "78.17.16.23")
    redis = _Redis()
    supervisor = MRTTSupervisor(redis)

    async def unreachable():
        return False, "78.17.16.23:56002: connection refused"

    monkeypatch.setattr(supervisor, "_remote_reachable", unreachable)
    for _ in range(3):
        payload = await supervisor._refresh_remote_status()
    assert payload["running"] is False
    assert int(redis.values["health:mrtt:fails"]) == 3
    assert "mrtt" in redis.sets["protocols:disabled"]

    generator = sg.SubGenerator(redis)
    body = await generator.generate(
        "tok", "Android Rawline", {"custom_direct_domains": []}, platform_override="android"
    )
    assert "0-mrtt" not in _tags(body)
    checker = hc.HealthChecker(redis, _Notifier())
    checker.session = _Session()
    result = await checker.check_protocol("1", "mrtt")
    assert result["status"] == "down"


async def test_remote_mrtt_start_and_stop_supervisor(monkeypatch):
    from app.services.mrtt_supervisor import MRTTSupervisor

    _setup_mrtt(monkeypatch)
    monkeypatch.setattr(config, "MRTT_REMOTE_HOST", "78.17.16.23")
    redis = _Redis()
    supervisor = MRTTSupervisor(redis)

    async def reachable():
        return True, ""

    monkeypatch.setattr(supervisor, "_remote_reachable", reachable)
    assert await supervisor.start() is True
    status = await supervisor.status()
    assert status["running"] is True
    assert status["mode"] == "remote"
    await supervisor.stop()
    assert supervisor.is_running() is False
