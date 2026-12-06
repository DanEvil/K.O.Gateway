"""Гео-балансировка: фолбэк по загрузке и выбор ближайшей ноды."""

import json

from app.services.geo_balancer import GeoBalancer, haversine_km
from app.services import sub_generator as sg
from tests.test_singbox_config import CFG


def test_haversine_moscow_spb():
    distance = haversine_km(55.7558, 37.6173, 59.9343, 30.3351)
    assert 600 < distance < 700


async def test_rank_without_mmdb_sorts_by_bandwidth(tmp_path):
    balancer = GeoBalancer(tmp_path / "missing.mmdb")
    servers = [
        {"id": 1, "base_url": "https://a:2860/wdtt", "bandwidth_percent": 90},
        {"id": 2, "base_url": "https://b:2860/wdtt", "bandwidth_percent": 5},
        {"id": 3, "base_url": "https://c:2860/wdtt", "bandwidth_percent": 40},
    ]
    ranked = await balancer.rank_servers(servers, client_ip="8.8.8.8")
    assert [server["id"] for server in ranked] == [2, 3, 1]


async def test_rank_prefers_nearest_with_load(monkeypatch, tmp_path):
    balancer = GeoBalancer(tmp_path / "missing.mmdb")

    def fake_lookup(ip):
        return {"country_code": "RU", "latitude": 55.7558, "longitude": 37.6173}

    monkeypatch.setattr(balancer, "lookup", fake_lookup)
    servers = [
        {"id": 1, "base_url": "https://de:2860/wdtt", "country_code": "DE",
         "bandwidth_percent": 10},
        {"id": 2, "base_url": "https://ru:2860/wdtt", "country_code": "RU",
         "bandwidth_percent": 30},
        {"id": 3, "base_url": "https://fi:2860/wdtt", "country_code": "FI",
         "bandwidth_percent": 5},
    ]
    ranked = await balancer.rank_servers(servers, client_ip="5.5.5.5")
    assert ranked[0]["id"] == 2  # Москва ближе Хельсинки и Берлина


def test_subscription_puts_geo_node_first():
    server = {
        "id": 7,
        "base_url": "https://fi-node.example:2860/wdtt",
        "reality_pbk": CFG["VLESS_PUBLIC_KEY"],
        "reality_sni": "ya.ru",
        "reality_sid": "deadbeef",
    }
    profile = json.loads(sg.build_smart_subscription(
        "android", "K.O.", cfg=type("C", (), {k: v for k, v in CFG.items()})(),
        ranked_servers=[server],
    ))
    auto = next(item for item in profile["outbounds"] if item["tag"] == "auto-select")
    assert auto["outbounds"][0] == "0-geo-7"
    geo = next(item for item in profile["outbounds"] if item["tag"] == "0-geo-7")
    assert geo["server"] == "fi-node.example"
    assert geo["connect_timeout"] == "2s"


def test_x_real_ip_has_priority():
    from app.services.geo_balancer import client_ip_from_request

    class _Client:
        host = "10.0.0.1"

    class _Request:
        headers = {"x-real-ip": "203.0.113.5", "x-forwarded-for": "198.51.100.7, 10.0.0.1"}
        client = _Client()

    assert client_ip_from_request(_Request()) == "203.0.113.5"
