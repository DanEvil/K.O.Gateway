"""Тесты мостов звонков (WB Stream, Телемост, VK Call)."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


class FakeRedis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    async def get(self, key: str) -> str | None:
        return self.values.get(key)

    async def set(self, key: str, value: str, ex: int = 0) -> None:
        self.values[key] = value

    def pipeline(self):
        return FakePipeline(self)


class FakePipeline:
    def __init__(self, redis: FakeRedis) -> None:
        self._redis = redis
        self._ops: list[tuple[str, str, str, int | None]] = []

    def set(self, key: str, value: str, ex: int | None = None) -> None:
        self._ops.append(("set", key, value, ex))

    async def execute(self) -> None:
        for op, key, value, ex in self._ops:
            self._redis.values[key] = value


# ---------------------------------------------------------------------------
# конфиг
# ---------------------------------------------------------------------------


def test_bridge_config_defaults(monkeypatch):
    """Проверяем значения по умолчанию для переменных мостов."""
    monkeypatch.setattr("config.WB_BRIDGE_ENABLED", True)
    monkeypatch.setattr("config.WB_BRIDGE_LINK", "")
    monkeypatch.setattr("config.TELEMOST_BRIDGE_ENABLED", True)
    monkeypatch.setattr("config.TELEMOST_BRIDGE_LINK", "")
    monkeypatch.setattr("config.VK_BRIDGE_LINK", "")
    monkeypatch.setattr("config.BRIDGE_NODE_HOST", "")
    monkeypatch.setattr("config.BRIDGE_NODE_PORT", 22)
    monkeypatch.setattr("config.BRIDGE_NODE_USER", "root")
    monkeypatch.setattr("config.BRIDGE_NODE_PASSWORD", "")
    monkeypatch.setattr("config.BRIDGE_NODE_KEY", "")
    monkeypatch.setattr(
        "config.BRIDGE_LINKS_FILE", "/var/run/whitelist-bypass/active_links.txt"
    )
    monkeypatch.setattr("config.BRIDGE_LINKS_TTL", 300)
    monkeypatch.setattr(
        "config.BRIDGE_SYSTEMD_SERVICES", "wbstream-bridge,telemost-bridge,vk-bridge"
    )

    from app.core import config as cfg

    assert cfg.WB_BRIDGE_ENABLED is True
    assert cfg.TELEMOST_BRIDGE_ENABLED is True
    assert cfg.BRIDGE_LINKS_TTL == 300


# ---------------------------------------------------------------------------
# CallBridgeManager
# ---------------------------------------------------------------------------


async def test_manager_uses_env_fallback_when_node_unavailable():
    """Без SSH-ноды менеджер возвращает ссылки из .env."""
    from app.services.call_bridge_manager import CallBridgeManager

    manager = CallBridgeManager(redis_client=None)
    manager.ssh_host = ""

    manager._wb_bridge_link = "wbstream://room-123"
    manager._telemost_bridge_link = "https://yandex.ru/room-456"
    manager._vk_bridge_link = "https://vk.com/call-789"

    link = await manager.get_bridge_link("wbstream")
    assert link == "wbstream://room-123"

    link = await manager.get_bridge_link("telemost")
    assert link == "https://yandex.ru/room-456"

    link = await manager.get_bridge_link("vk")
    assert link == "https://vk.com/call-789"

    all_links = await manager.get_all_bridge_links()
    assert set(all_links.keys()) == {"wbstream", "telemost", "vk"}


async def test_manager_returns_none_for_disabled_bridge():
    """Выключенный мост не возвращает ссылку."""
    from app.services.call_bridge_manager import CallBridgeManager

    manager = CallBridgeManager(redis_client=None)
    manager.ssh_host = ""
    manager.wb_bridge_enabled = False
    manager._wb_bridge_link = "wbstream://disabled-room"

    link = await manager.get_bridge_link("wbstream")
    assert link is None


async def test_manager_caches_link_in_redis():
    """Ссылка кэшируется в Redis на заданный TTL."""
    redis = FakeRedis()
    from app.services.call_bridge_manager import CallBridgeManager

    manager = CallBridgeManager(redis_client=redis)
    manager.ssh_host = ""
    manager._wb_bridge_link = "wbstream://cached-room"

    link = await manager.get_bridge_link("wbstream")
    assert link == "wbstream://cached-room"

    # Проверяем запись в кэш
    cached = await redis.get("bridge:links:wbstream")
    assert cached == "wbstream://cached-room"


async def test_manager_prefers_cache_over_env():
    """Кэш Redis имеет приоритет над .env."""
    redis = FakeRedis()
    redis.values["bridge:links:wbstream"] = "wbstream://cached-room"
    from app.services.call_bridge_manager import CallBridgeManager

    manager = CallBridgeManager(redis_client=redis)
    manager.ssh_host = ""
    manager._wb_bridge_link = "wbstream://env-room"

    link = await manager.get_bridge_link("wbstream")
    assert link == "wbstream://cached-room"


async def test_manager_ssh_fetch_link():
    """Получение ссылки с ноды по SSH (мокированное подключение)."""
    redis = FakeRedis()
    from app.services.call_bridge_manager import CallBridgeManager

    manager = CallBridgeManager(redis_client=redis)
    manager.ssh_host = "78.17.16.23"
    manager.ssh_port = 22
    manager._ssh_user = "root"
    manager._ssh_password = "secret"
    manager._ssh_key = ""
    manager.links_file = "/var/run/whitelist-bypass/active_links.txt"
    manager._breaker = None  # отключаем circuit breaker для теста

    # Мокаем _ssh_connect напрямую
    mock_conn = MagicMock()
    mock_result = MagicMock()
    mock_result.stdout = (
        "wbstream wbstream://node-room-999\nvk https://vk.com/call-node\n"
    )
    mock_result.stderr = ""
    mock_result.exit_status = 0
    mock_conn.run = AsyncMock(return_value=mock_result)
    # async with mock_conn as conn: → conn = mock_conn
    mock_conn.__aenter__ = AsyncMock(return_value=mock_conn)
    mock_conn.__aexit__ = AsyncMock(return_value=None)

    async def mock_ssh_connect():
        return mock_conn

    with patch.object(
        manager, "_ssh_connect", mock_ssh_connect
    ):
        link = await manager.get_bridge_link("wbstream")
        assert link == "wbstream://node-room-999"

        # Проверяем кэширование
        cached = await redis.get("bridge:links:wbstream")
        assert cached == "wbstream://node-room-999"


async def test_manager_get_best_bridge_priority():
    """Приоритет мостов: wbstream → telemost → vk."""
    redis = FakeRedis()
    from app.services.call_bridge_manager import CallBridgeManager

    manager = CallBridgeManager(redis_client=redis)
    manager.ssh_host = ""
    manager._wb_bridge_link = "wbstream://best-room"
    manager._telemost_bridge_link = "https://yandex.ru/telemost-room"
    manager._vk_bridge_link = "https://vk.com/vk-room"

    provider, link = await manager.get_best_bridge()
    assert provider == "wbstream"
    assert link == "wbstream://best-room"


async def test_manager_restart_service():
    """Перезапуск systemd-сервиса моста на ноде."""
    from app.services.call_bridge_manager import CallBridgeManager

    manager = CallBridgeManager(redis_client=None)
    manager.ssh_host = "78.17.16.23"
    manager.ssh_port = 22
    manager._ssh_user = "root"
    manager._ssh_password = "secret"
    manager._ssh_key = ""

    mock_conn = MagicMock()
    mock_result = MagicMock()
    mock_result.stdout = ""
    mock_result.stderr = ""
    mock_result.exit_status = 0
    mock_conn.run = AsyncMock(return_value=mock_result)
    mock_conn.__aenter__ = AsyncMock(return_value=mock_conn)
    mock_conn.__aexit__ = AsyncMock(return_value=None)

    async def mock_ssh_connect():
        return mock_conn

    with patch.object(
        manager, "_ssh_connect", mock_ssh_connect
    ):
        ok = await manager.restart_bridge_service("wbstream")
        assert ok is True
        mock_conn.run.assert_called_once()
        call_args = mock_conn.run.call_args[0][0]
        assert "systemctl restart wbstream-bridge" in call_args


async def test_manager_restart_service_failure():
    """Перезапуск сервиса с неудачей (неверный статус)."""
    from app.services.call_bridge_manager import CallBridgeManager

    manager = CallBridgeManager(redis_client=None)
    manager.ssh_host = "78.17.16.23"
    manager.ssh_port = 22
    manager._ssh_user = "root"
    manager._ssh_password = "secret"
    manager._ssh_key = ""

    mock_conn = MagicMock()
    mock_result = MagicMock()
    mock_result.stdout = ""
    mock_result.stderr = "Unit not found"
    mock_result.exit_status = 1
    mock_conn.run = AsyncMock(return_value=mock_result)
    mock_conn.__aenter__ = AsyncMock(return_value=mock_conn)
    mock_conn.__aexit__ = AsyncMock(return_value=None)

    async def mock_ssh_connect():
        return mock_conn

    with patch.object(
        manager, "_ssh_connect", mock_ssh_connect
    ):
        ok = await manager.restart_bridge_service("wbstream")
        assert ok is False


async def test_manager_push_event():
    """Отправка события в Redis."""
    redis = FakeRedis()
    from app.services.call_bridge_manager import CallBridgeManager

    manager = CallBridgeManager(redis_client=redis)
    await manager._push_event("info", "test message", provider="wbstream")
    # Событие должно быть в system:events (push_event из events.py)
    # В нашем FakeRedis просто проверяем, что нет исключения


# ---------------------------------------------------------------------------
# Интеграция с /api/v1/me и sing-box профилем для iOS
# ---------------------------------------------------------------------------

async def test_api_me_returns_call_bridges():
    """GET /api/v1/me отдаёт объект call_bridges со ссылками на комнаты."""
    import httpx
    from app.main import app

    redis = FakeRedis()
    redis.values["bridge:links:wbstream"] = "wbstream://test-room-1"
    redis.values["bridge:links:telemost"] = "https://yandex.ru/telemost/test"
    redis.values["bridge:links:vk"] = "https://vk.com/call/test"

    from app.services.call_bridge_manager import CallBridgeManager

    manager = CallBridgeManager(redis_client=redis)
    manager.ssh_host = ""

    # Мокаем get_bridge_manager по месту импорта в api_miniapp: там он
    # уже привязан к модулю, патч сервиса до вызова не дотянется.
    with patch(
        "app.web.routes.api_miniapp.get_bridge_manager",
        return_value=manager,
    ):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://t"
        ) as client:
            # Нужен валидный токен — мокаем verify_session
            import app.web.routes.api_miniapp as miniapp

            with patch.object(miniapp, "verify_session", return_value=42):
                with patch(
                    "app.web.routes.api_miniapp.get_customer",
                    return_value={
                        "telegram_id": 42,
                        "wdtt_password": "pw",
                        "expires_at": 9999999999,
                        "plan_id": "month",
                        "sub_token": "tok",
                        "server_id": 1,
                        "is_vip": False,
                        "is_paused": False,
                        "low_data_mode": False,
                        "expert_mode": False,
                        "agreed_to_terms_at": 0,
                        "custom_direct_domains": [],
                    },
                ):
                    with patch(
                        "app.web.routes.api_miniapp.has_used_trial",
                        return_value=False,
                    ):
                        with patch(
                            "app.web.routes.api_miniapp.get_plan",
                            return_value={"id": "month", "name": "Month", "max_devices": 3, "days": 30, "price": 100, "traffic_gb": 0},
                        ):
                            response = await client.get(
                                "/api/me?platform=ios",
                                headers={"Authorization": "Bearer fake-token"},
                            )
            assert response.status_code == 200, f"Expected 200, got {response.status_code}: {response.text}"
            data = response.json()
            assert "call_bridges" in data, f"call_bridges missing from response: {data}"
            cb = data["call_bridges"]
            assert cb.get("wbstream") == "wbstream://test-room-1"
            assert cb.get("telemost") == "https://yandex.ru/telemost/test"
            assert cb.get("vk") == "https://vk.com/call/test"
            assert "whitelist_bypass_proxy_ipa" in data


def test_ios_subscription_has_call_bridge_socks_outbound():
    """Подписка для iOS содержит outbound CallBridge_iOS_SOCKS (127.0.0.1:1080)."""
    from app.services import sub_generator as sg

    cfg = type(
        "C",
        (),
        {
            "WB_BRIDGE_ENABLED": True,
            "TELEMOST_BRIDGE_ENABLED": True,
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
            "VLESS_PROTOCOL": "tcp",
            "VLESS_TLS": True,
            "VLESS_XHTTP_ENABLED": False,
            "VLESS_XHTTP_HOST": "",
            "VLESS_XHTTP_PORT": 443,
            "VLESS_XHTTP_PATH": "/xhttp",
            "EXTRA_SINGBOX_OUTBOUNDS": "",
            "SUB_URLTEST_URL": "",
            "CDN_HOST": "",
            "BRAND_NAME": "K.O. Gateway",
            "MRTT_ENABLED": False,
            "HYSTERIA2_ENABLED": False,
        },
    )()

    profile = json.loads(sg.build_smart_subscription("ios", "K.O.", cfg=cfg))
    socks = next(
        (o for o in profile["outbounds"] if o.get("tag") == "CallBridge_iOS_SOCKS"),
        None,
    )
    assert socks is not None, "CallBridge_iOS_SOCKS outbound missing from iOS profile"
    assert socks["type"] == "socks"
    assert socks["server"] == "127.0.0.1"
    assert socks["server_port"] == 1080
    assert socks["version"] == "5"
    # auto-select должен содержать этот outbound
    auto = next(o for o in profile["outbounds"] if o["tag"] == "auto-select")
    assert "CallBridge_iOS_SOCKS" in auto["outbounds"]


def test_call_bridge_socks_uri():
    """build_socks_uri возвращает готовый socks:// ссылку."""
    from app.services import vless_links

    import app.core.config as cfg_module

    # Включаем мосты
    cfg_module.WB_BRIDGE_ENABLED = True
    uri = vless_links.build_socks_uri()
    assert uri == "socks://127.0.0.1:1080#CallBridge_Telemost_WB"

    # Выключаем — возвращает None
    cfg_module.WB_BRIDGE_ENABLED = False
    cfg_module.TELEMOST_BRIDGE_ENABLED = False
    uri = vless_links.build_socks_uri()
    assert uri is None


# ---------------------------------------------------------------------------
# миграция (проверка структуры файла)
# ---------------------------------------------------------------------------


def test_migration_revision_structure():
    """Проверяем, что файл миграции существует и имеет правильную структуру."""
    migration_path = Path(__file__).resolve().parents[1] / "app" / "db" / "migrations" / "versions" / "0011_call_bridges.py"
    assert migration_path.exists(), "Миграция 0011_call_bridges не найдена"

    content = migration_path.read_text(encoding="utf-8")
    assert 'revision = "0011_call_bridges"' in content
    assert 'down_revision = "0010_vk_token_pool"' in content
    assert "call_bridges" in content
    assert "wb_bridge_link" in content
    assert "telemost_bridge_link" in content
    assert "vk_bridge_link" in content
