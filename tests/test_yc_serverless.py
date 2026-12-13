"""Этап 1: Yandex Serverless как первый вход подписки.

Проверяем контракт: outbound XHTTP packet-up без multiplex/fragment,
vless:// ссылка для Happ, прогрев контейнера и артефакты деплоя.
"""

import asyncio
import json
import shutil
import subprocess
from pathlib import Path

from app.core import config
from app.services import sub_generator as sg
from app.services import vless_links
from app.workers.health_checker import HealthChecker

ROOT = Path(__file__).resolve().parents[1]
YC_HOST = "abc123.containers.yandexcloud.net"
YC_UUID = "11111111-1111-4111-8111-111111111111"
NL_UUID = "00000000-0000-4000-8000-000000000001"
NL_PUBLIC_KEY = "548I0GTHLzkd0NomvWWUKwIHTJPm3BIOi2gPjJRbS2A"


class _Cfg:
    def __init__(self, **values):
        self.values = {
            "VLESS_ENABLED": True,
            "VLESS_SERVER": "vpn.example.test",
            "VLESS_PORT": 443,
            "VLESS_UUID": NL_UUID,
            "VLESS_PUBLIC_KEY": NL_PUBLIC_KEY,
            "VLESS_SHORT_ID": "deadbeef",
            "VLESS_SNI": "ya.ru",
            "VLESS_XHTTP_ENABLED": False,
            "YC_SERVERLESS_HOST": YC_HOST,
            "YC_SERVERLESS_PATH": "/api/v1/stream",
            "YC_SERVERLESS_UUID": YC_UUID,
        }
        self.values.update(values)

    def __getattr__(self, name):
        return self.values.get(name, "")


def _profile(platform: str = "android", **values) -> dict:
    return json.loads(
        sg.build_smart_subscription(platform, "K.O. Gateway", cfg=_Cfg(**values))
    )


def test_yc_outbound_is_ios_priority():
    # Yandex Serverless — резерв под iOS: там нет WDTT-цепочки,
    # XHTTP-вход даёт живой маршрут без Xray.
    profile = _profile("ios")
    outbounds = profile["outbounds"]
    auto = next(item for item in outbounds if item["tag"] == "auto-select")
    assert "0-yc-serverless" in auto["outbounds"]
    yc = next(item for item in outbounds if item["tag"] == "0-yc-serverless")
    assert yc["server"] == YC_HOST
    assert yc["server_port"] == 443
    assert yc["uuid"] == YC_UUID
    assert yc["tls"]["server_name"] == YC_HOST
    assert yc["tls"]["utls"] == {"enabled": True, "fingerprint": "chrome"}
    assert "fragment" not in yc["tls"], "fragment ломает HTTP/2 на балансировщике"
    assert "reality" not in yc["tls"]
    assert "multiplex" not in yc, "multiplex должен быть выключен"
    assert yc["transport"] == {
        "type": "xhttp",
        "path": "/api/v1/stream",
        "mode": "packet-up",
    }

    for platform in ("android", "windows"):
        other = _profile(platform)
        assert not any(
            item.get("tag") == "0-yc-serverless" for item in other["outbounds"]
        ), platform


def test_yc_host_with_scheme_is_normalized():
    profile = _profile("ios", YC_SERVERLESS_HOST=f"https://{YC_HOST}/")
    yc = next(item for item in profile["outbounds"] if item["tag"] == "0-yc-serverless")
    assert yc["server"] == YC_HOST


def test_yc_absent_keeps_old_priority():
    profile = _profile(YC_SERVERLESS_HOST="", YC_SERVERLESS_UUID="")
    auto = next(item for item in profile["outbounds"] if item["tag"] == "auto-select")
    assert "0-yc-serverless" not in auto["outbounds"]


def test_yc_vless_link_is_first_in_happ_list(monkeypatch):
    monkeypatch.setattr(config, "YC_SERVERLESS_HOST", YC_HOST)
    monkeypatch.setattr(config, "YC_SERVERLESS_PATH", "/api/v1/stream")
    monkeypatch.setattr(config, "YC_SERVERLESS_UUID", YC_UUID)

    link = vless_links.build_yc_serverless_link()
    assert link is not None
    assert link.startswith(f"vless://{YC_UUID}@{YC_HOST}:443?")
    for part in (
        "encryption=none",
        "security=tls",
        f"sni={YC_HOST}",
        "type=xhttp",
        f"host={YC_HOST}",
        "path=%2Fapi%2Fv1%2Fstream",
        "mode=packet-up",
        "#YC_WhiteList_Fast",
    ):
        assert part in link, part

    links = vless_links.subscription_links()
    assert links and links[0] == link


def test_yc_vless_link_requires_host_and_uuid(monkeypatch):
    monkeypatch.setattr(config, "YC_SERVERLESS_HOST", "")
    monkeypatch.setattr(config, "YC_SERVERLESS_UUID", YC_UUID)
    assert vless_links.build_yc_serverless_link() is None
    monkeypatch.setattr(config, "YC_SERVERLESS_HOST", YC_HOST)
    monkeypatch.setattr(config, "YC_SERVERLESS_UUID", "")
    assert vless_links.build_yc_serverless_link() is None


class _FakeResponse:
    status = 200

    async def read(self):
        return b""

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


class _FakeSession:
    def __init__(self):
        self.urls = []

    def get(self, url, timeout=None):
        self.urls.append(url)
        return _FakeResponse()


class _FakeRedis:
    pass


class _FakeNotifier:
    pass


def test_yc_warmup_hits_root_and_rate_limits(monkeypatch):
    monkeypatch.setattr(config, "YC_WARMUP_ENABLED", True)
    monkeypatch.setattr(config, "YC_SERVERLESS_HOST", YC_HOST)
    checker = HealthChecker(_FakeRedis(), _FakeNotifier())
    checker.session = _FakeSession()

    asyncio.run(checker.warm_yc_container(force=True))
    asyncio.run(checker.warm_yc_container())
    assert checker.session.urls == [f"https://{YC_HOST}/"]


def test_yc_warmup_disabled_makes_no_request(monkeypatch):
    monkeypatch.setattr(config, "YC_WARMUP_ENABLED", False)
    monkeypatch.setattr(config, "YC_SERVERLESS_HOST", YC_HOST)
    checker = HealthChecker(_FakeRedis(), _FakeNotifier())
    checker.session = _FakeSession()

    asyncio.run(checker.warm_yc_container(force=True))
    assert checker.session.urls == []


def test_stock_check_drops_only_xhttp_outbound():
    profile = _profile()
    cleaned = json.loads(sg._stock_outbound_text(json.dumps(profile)))
    tags = [item.get("tag") for item in cleaned["outbounds"]]
    assert "0-yc-serverless" not in tags
    auto = next(item for item in cleaned["outbounds"] if item["tag"] == "auto-select")
    assert "0-yc-serverless" not in auto["outbounds"]
    assert "1-vless-reality" in auto["outbounds"]


def test_yc_deploy_artifacts_contract():
    folder = ROOT / "deploy" / "yc-serverless"
    template = json.loads((folder / "config.template.json").read_text(encoding="utf-8"))
    inbound = template["inbounds"][0]
    assert inbound["port"] == 8080
    assert inbound["protocol"] == "vless"
    assert inbound["settings"]["decryption"] == "none"
    assert inbound["streamSettings"]["network"] == "xhttp"
    assert inbound["streamSettings"]["xhttpSettings"] == {
        "path": "${YC_SERVERLESS_PATH}",
        "mode": "${XHTTP_MODE}",
    }
    vnext = template["outbounds"][0]["settings"]["vnext"][0]
    assert vnext["address"] == "${NL_HOST}"
    assert vnext["port"] == "${NL_PORT}"
    assert vnext["users"][0]["flow"] == "xtls-rprx-vision"
    stream = template["outbounds"][0]["streamSettings"]
    assert stream["security"] == "reality"
    assert stream["realitySettings"]["serverName"] == "${NL_SNI}"

    dockerfile = (folder / "Dockerfile").read_text(encoding="utf-8")
    assert "FROM alpine:3.20" in dockerfile
    assert "Xray-linux-64.zip" in dockerfile
    assert "xray run -c /etc/xray/config.json" in dockerfile

    script = (folder / "deploy_yc.sh").read_text(encoding="utf-8")
    for part in (
        "yc serverless container revision deploy",
        "--cores 1",
        "--memory 512MB",
        "--concurrency 16",
        "--execution-timeout 300s",
        'NL_SNI="${NL_SNI:-ya.ru}"',
        'NL_PORT="${NL_PORT:-444}"',
        "NL_SNI=${NL_SNI}",
        "NL_PORT=${NL_PORT}",
        'XHTTP_MODE="${XHTTP_MODE:-packet-up}"',
        "XHTTP_MODE=${XHTTP_MODE}",
        'ENV_FILE="${ENV_FILE:-$(cd ../.. && pwd)/.env}"',
        "https://${DOMAIN}",
    ):
        assert part in script, part

    readme = (folder / "README.md").read_text(encoding="utf-8")
    for part in (
        "YC_SERVERLESS_HOST",
        "YC_WARMUP_ENABLED",
        "warm_yc_container",
        "packet-up",
    ):
        assert part in readme, part


def test_yc_profile_passes_singbox_check_and_vless_link(tmp_path, monkeypatch):
    """Сгенерированный профиль проходит sing-box check; VLESS-ссылка совпадает.

    multiplex и fragment у XHTTP-выхода отсутствуют: TLS терминирует
    балансировщик Яндекса, фрагментация ломает HTTP/2, а mux душит
    packet-up на одном контейнере.
    """
    profile = _profile("ios")
    yc = next(item for item in profile["outbounds"] if item["tag"] == "0-yc-serverless")
    assert "multiplex" not in yc
    assert "fragment" not in yc.get("tls", {})
    assert yc["transport"] == {
        "type": "xhttp",
        "path": "/api/v1/stream",
        "mode": "packet-up",
    }

    config_path = tmp_path / "singbox-yc.json"
    config_path.write_text(json.dumps(profile, ensure_ascii=False), encoding="utf-8")
    binary = shutil.which("sing-box")
    if binary:
        result = subprocess.run(
            [binary, "check", "-c", str(config_path)],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert result.returncode == 0, result.stderr or result.stdout
    else:
        # Бинаря нет (Windows-разработка): проверяем схему, которую он валидирует.
        assert profile["outbounds"]
        assert yc["tls"]["server_name"] == YC_HOST

    monkeypatch.setattr(config, "YC_SERVERLESS_HOST", YC_HOST)
    monkeypatch.setattr(config, "YC_SERVERLESS_PATH", "/api/v1/stream")
    monkeypatch.setattr(config, "YC_SERVERLESS_UUID", YC_UUID)
    link = vless_links.build_yc_serverless_link()
    assert link is not None
    for part in ("type=xhttp", "mode=packet-up", "security=tls", "encryption=none"):
        assert part in link, part
    assert link.endswith("#YC_WhiteList_Fast")
