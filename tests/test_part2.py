"""Part 2: зеркало .srs, ротация доменов, health-check, выдача подписки."""

import json
import time

import httpx
import pytest

from app.core import config
from app.services import sub_generator as sg
from app.workers import health_checker as hc
from app.workers import ruleset_updater as ru

CFG = {
    "VLESS_ENABLED": True,
    "VLESS_SERVER": "vpn.example.test",
    "VLESS_PORT": 443,
    "VLESS_UUID": "00000000-0000-4000-8000-000000000001",
    "VLESS_SECURITY": "reality",
    "VLESS_SNI": "ya.ru",
    "VLESS_FINGERPRINT": "chrome",
    "VLESS_PUBLIC_KEY": "548I0GTHLzkd0NomvWWUKwIHTJPm3BIOi2gPjJRbS2A",
    "VLESS_SHORT_ID": "deadbeef",
    "VLESS_FLOW": "xtls-rprx-vision",
    "VLESS_XHTTP_ENABLED": True,
    "VLESS_XHTTP_HOST": "app.example.test",
    "VLESS_XHTTP_PORT": 443,
    "VLESS_XHTTP_PATH": "/xhttp",
    "EXTRA_SINGBOX_OUTBOUNDS": "",
    "SUB_URLTEST_URL": "",
}


class _Cfg:
    def __getattr__(self, name):
        return CFG.get(name, "")


def test_disabled_protocol_excluded_from_subscription():
    profile = json.loads(sg.build_smart_subscription(
        "android", "K.O.", cfg=_Cfg(), excluded={"vless_reality"}
    ))
    tags = {item["tag"] for item in profile["outbounds"]}
    assert "1-vless-reality" not in tags
    assert not any(item["type"] == "urltest" for item in profile["outbounds"])
    # XHTTP живёт только в ручном селекторе: stock sing-box его не умеет.
    assert "3-vless-ws-front" in tags
    reserve = next(item for item in profile["outbounds"] if item["tag"] == "reserve-manual")
    assert "3-vless-xhttp-front" in reserve["outbounds"]


def test_all_primary_down_falls_back_to_reality():
    profile = json.loads(sg.build_smart_subscription(
        "ios",
        "K.O.",
        cfg=_Cfg(),
        excluded={"vless_reality", "vless_xhttp", "vless_ws_front", "call_bridge", "yc_serverless"},
    ))
    assert profile["route"]["final"] == "0-vless-reality-fallback"
    tags = [item["tag"] for item in profile["outbounds"]]
    assert "0-vless-reality-fallback" in tags
    assert not any(item["type"] == "urltest" for item in profile["outbounds"])


def test_rule_sets_use_active_domain_and_dns(monkeypatch):
    monkeypatch.setattr(config, "get_active_sub_domain", lambda: "sub.example.test")
    profile = json.loads(sg.build_smart_subscription("android", "K.O.", cfg=_Cfg()))
    urls = [item["url"] for item in profile["route"]["rule_set"]]
    assert all(url.startswith("https://sub.example.test/static/rulesets/") for url in urls)
    assert len(urls) == 4
    dns_tags = [rule.get("rule_set") for rule in profile["dns"]["rules"] if rule.get("rule_set")]
    assert "geosite-ru" in dns_tags
    assert profile["dns"]["final"] == "dns-remote"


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
    def __init__(self, status=200):
        self.status = status

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def read(self):
        return b"ok"


class _Session:
    def __init__(self, status=200):
        self.status = status
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append(str(url))
        return _Response(self.status)


class _Notifier:
    def __init__(self):
        self.alerts = []

    async def send_alert(self, text, **kwargs):
        self.alerts.append(text)
        return True


async def test_sub_generator_reads_disabled_set(monkeypatch):
    for key, value in CFG.items():
        monkeypatch.setattr(config, key, value)
    monkeypatch.setattr(config, "get_active_sub_domain", lambda: "sub.example.test")
    redis = _Redis()
    redis.sets["protocols:disabled"] = {"vless_xhttp"}
    generator = sg.SubGenerator(redis)
    body = await generator.generate("tok", "Android Rawline", {"custom_direct_domains": []})
    profile = json.loads(body)
    assert "3-vless-xhttp-front" not in {item["tag"] for item in profile["outbounds"]}
    assert redis.values.get("sub:tok:android") == body
    await generator.invalidate("tok")
    assert "sub:tok:android" not in redis.values


async def test_domain_rotation_picks_first_alive(monkeypatch):
    redis = _Redis()
    monkeypatch.setattr(config, "SUB_DOMAINS", ["dead.example.test", "live.example.test"])
    checker = hc.HealthChecker(redis, _Notifier())

    class _DomainSession(_Session):
        def get(self, url, **kwargs):
            self.calls.append(str(url))
            if "dead" in str(url):
                raise OSError("unreachable")
            return _Response(200)

    checker.session = _DomainSession()
    chosen = await checker.check_sub_domains()
    assert chosen == "live.example.test"
    assert redis.values["active_sub_domain"] == "live.example.test"
    assert config.get_active_sub_domain() == "live.example.test"


async def test_protocol_probe_and_three_failures(monkeypatch):
    redis = _Redis()
    notifier = _Notifier()
    checker = hc.HealthChecker(redis, notifier)
    checker.session = _Session(200)

    async def ok_probe(host, port):
        return 40

    monkeypatch.setattr(checker, "_tcp_probe", ok_probe)
    result = await checker.check_protocol("1", "vless_reality")
    assert result["status"] == "online"
    assert json.loads(redis.values["proto_health:1:vless_reality"])["status"] == "online"

    async def down_probe(host, port):
        raise OSError("connection refused")

    monkeypatch.setattr(checker, "_tcp_probe", down_probe)
    checker.session = _Session(500)
    for _ in range(3):
        result = await checker.check_protocol("1", "vless_reality")
    assert result["status"] == "down"
    assert "vless_reality" in redis.sets["protocols:disabled"]
    assert notifier.alerts


def test_protocol_target_ports():
    checker = hc.HealthChecker(_Redis(), _Notifier())
    assert checker._protocol_target("vless_reality")[1] == 443
    assert checker._protocol_target("dnstt")[1] == 53
    assert checker._protocol_target("mrtt")[1] == 56000
    assert checker._protocol_target("hysteria2")[2] == "udp"


def test_srs_magic_validation():
    assert ru.is_valid_srs(b"SRS" + b"\x01" * 32)
    assert not ru.is_valid_srs(b"<!DOCTYPE html><html>error page</html>")
    assert not ru.is_valid_srs(b"short")


async def test_ruleset_falls_back_to_mirror(monkeypatch, tmp_path):
    monkeypatch.setattr(ru, "RULESET_DIR", tmp_path)
    payload = b"SRS" + b"\x02" * 64

    def handler(request: httpx.Request) -> httpx.Response:
        if "raw.githubusercontent.com" in str(request.url):
            return httpx.Response(503, text="blocked")
        if "cdn.jsdelivr.net" in str(request.url):
            return httpx.Response(200, content=payload)
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        ok = await ru.download_ruleset(
            client, "geoip-ru.srs",
            sources={"geoip-ru.srs": ("SagerNet/sing-geoip", "geoip-ru.srs")},
        )
    assert ok is True
    assert (tmp_path / "geoip-ru.srs").read_bytes() == payload
    assert not (tmp_path / ".geoip-ru.srs.tmp").exists()


async def test_encrypted_backup_roundtrip(monkeypatch, tmp_path):
    import base64
    import io
    import sqlite3
    import zipfile

    from cryptography.fernet import Fernet

    from app.core.security import DataEncryptor
    from app.workers.backup_worker import BackupWorker

    key = Fernet.generate_key().decode()
    db_path = tmp_path / "backup.db"
    connection = sqlite3.connect(db_path)
    connection.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, name TEXT)")
    connection.execute("INSERT INTO t (name) VALUES ('alice')")
    connection.commit()
    connection.close()

    monkeypatch.setattr(config, "DB_PATH", str(db_path))
    monkeypatch.setattr(config, "DB_ENCRYPTION_KEY", key)
    monkeypatch.setattr(config, "BACKUP_CHAT_ID", 555)

    captured = {}

    class _DocNotifier:
        async def send_document(self, path, chat_id=None, caption=""):
            captured["chat_id"] = chat_id
            captured["data"] = path.read_bytes()
            return True

    worker = BackupWorker(_Redis(), _DocNotifier())
    assert await worker.create_backup() is True
    assert captured["chat_id"] == 555

    decrypted = DataEncryptor(key).decrypt(captured["data"].decode("ascii"))
    raw_zip = base64.b64decode(decrypted)
    with zipfile.ZipFile(io.BytesIO(raw_zip)) as archive:
        sql = archive.read("bot.sql").decode("utf-8")
    assert "alice" in sql


def test_hysteria2_second_echelon_and_low_data_reject():
    cfg = dict(
        CFG,
        HYSTERIA2_ENABLED=True,
        HYSTERIA2_SERVER="168.80.1.143",
        HYSTERIA2_PORT=443,
        HYSTERIA2_PASSWORD="secret",
        HYSTERIA2_OBFS="salamander",
        HYSTERIA2_OBFS_PASSWORD="obfs",
        CDN_HOST="",
    )
    profile = json.loads(sg.build_smart_subscription(
        "android", "K.O.", cfg=type("C", (), {k: v for k, v in cfg.items()})(),
        user={"low_data_mode": True},
    ))
    outbounds = {item["tag"]: item for item in profile["outbounds"]}
    assert outbounds["2-hysteria2"]["password"] == "secret"
    assert outbounds["2-hysteria2"]["obfs"]["type"] == "salamander"
    assert not any(item["type"] == "urltest" for item in profile["outbounds"])
    reject = [rule for rule in profile["route"]["rules"]
              if rule.get("action") == "reject" and "windowsupdate.com" in rule.get("domain_suffix", [])]
    assert reject, "low_data_mode должен блокировать обновления ОС"


def test_ios_ws_in_primary():
    # r-vless-ws — легаси WS-вход через VLESS_HOST; российский CDN теперь
    # отдельный маршрут 0-ru-cdn и проверяется в tests/test_cdn_route.py.
    cfg = dict(CFG, CDN_HOST="", VLESS_HOST="ws.example.test")
    profile = json.loads(sg.build_smart_subscription(
        "ios", "K.O.", cfg=type("C", (), {k: v for k, v in cfg.items()})()
    ))
    tags = [item["tag"] for item in profile["outbounds"]]
    assert "r-vless-ws" in tags
    assert not any(item["type"] == "urltest" for item in profile["outbounds"])


async def test_autorenew_worker_charges_saved_cards(monkeypatch):
    from app.db import database as dbmod
    from app.services import yookassa_service
    from app.workers import autorenew_worker

    now = int(time.time())
    row = {"telegram_id": 77, "expires_at": now + 3600, "plan_id": "month",
           "auto_renew": 1, "payment_method_id": "pm-1"}

    class _Cursor:
        async def fetchall(self):
            return [row]

    class _DB:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def execute(self, *args, **kwargs):
            return _Cursor()

    monkeypatch.setattr(dbmod, "conn", lambda: _DB())
    async def fake_plan(plan_id):
        return {"id": plan_id, "name": "Месяц", "days": 30, "price": 100}
    monkeypatch.setattr(dbmod, "get_plan", fake_plan)

    called = {}

    async def fake_renew(customer, plan, now=None):
        called["tg"] = customer["telegram_id"]
        return {"payment": {"id": "p1", "status": "succeeded"}}

    monkeypatch.setattr(yookassa_service, "maybe_auto_renew", fake_renew)
    result = await autorenew_worker.run_autorenew(None, _Redis(), now=now)
    assert result == 1
    assert called["tg"] == 77
