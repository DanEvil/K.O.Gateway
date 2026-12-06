"""Гео-балансировка нод по IP клиента (локальная GeoLite2-City.mmdb).

Алгоритм: расстояние по формуле гаверсинусов до ноды, умноженное на
коэффициент загрузки канала (bandwidth_percent). Если база GeoIP ещё не
скачана или IP не найден — обычная сортировка по загрузке.
"""

from __future__ import annotations

import logging
import math
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlsplit

import maxminddb

from app.core import config

log = logging.getLogger(__name__)

EARTH_RADIUS_KM = 6371.0

# Центроиды стран — фолбэк, если у ноды нет latitude/longitude.
COUNTRY_CENTROIDS: dict[str, tuple[float, float]] = {
    "RU": (55.7558, 37.6173),
    "KZ": (43.2389, 76.8897),
    "BY": (53.9006, 27.5590),
    "UA": (50.4501, 30.5234),
    "FI": (60.1699, 24.9384),
    "SE": (59.3293, 18.0686),
    "NO": (59.9139, 10.7522),
    "DK": (55.6761, 12.5683),
    "DE": (52.5200, 13.4050),
    "NL": (52.3676, 4.9041),
    "FR": (48.8566, 2.3522),
    "GB": (51.5074, -0.1278),
    "PL": (52.2297, 21.0122),
    "LV": (56.9496, 24.1052),
    "LT": (54.6872, 25.2797),
    "EE": (59.4370, 24.7536),
    "TR": (41.0082, 28.9784),
    "AE": (25.2048, 55.2708),
    "US": (40.7128, -74.0060),
    "CA": (43.6532, -79.3832),
    "SG": (1.3521, 103.8198),
    "JP": (35.6762, 139.6503),
    "HK": (22.3193, 114.1694),
}


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Кратчайшее расстояние по поверхности Земли, км."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))


def client_ip_from_request(request: Any) -> str:
    """Реальный IP: X-Real-IP -> первый X-Forwarded-For -> peer."""
    headers = getattr(request, "headers", {}) or {}
    real = (headers.get("x-real-ip") or "").strip()
    if real:
        return real
    forwarded = (headers.get("x-forwarded-for") or "").split(",", 1)[0].strip()
    if forwarded:
        return forwarded
    client = getattr(request, "client", None)
    return getattr(client, "host", "") or ""


class GeoBalancer:
    def __init__(self, db_path: str | Path | None = None) -> None:
        self.db_path = Path(db_path or getattr(config, "GEOIP_DB_PATH", "data/GeoLite2-City.mmdb"))
        self._reader: maxminddb.Reader | None = None
        self._loaded = False

    # ---------- GeoIP ----------

    def _open(self) -> maxminddb.Reader | None:
        if self._loaded:
            return self._reader
        self._loaded = True
        if not self.db_path.is_file():
            log.warning("geo: база %s не найдена — сортирую по загрузке", self.db_path)
            return None
        try:
            self._reader = maxminddb.open_database(str(self.db_path))
        except (OSError, ValueError) as exc:
            log.warning("geo: не удалось открыть %s: %s", self.db_path, exc)
            self._reader = None
        return self._reader

    def lookup(self, ip: str) -> dict[str, Any] | None:
        reader = self._open()
        if reader is None or not ip:
            return None
        try:
            record = reader.get(ip)
        except (ValueError, OSError):
            return None
        if not record:
            return None
        location = record.get("location") or {}
        country = (record.get("country") or {}).get("iso_code") or ""
        lat, lon = location.get("latitude"), location.get("longitude")
        if lat is None or lon is None:
            return {"country_code": country}
        return {"country_code": country, "latitude": float(lat), "longitude": float(lon)}

    # ---------- ноды ----------

    def server_coordinates(self, server: dict) -> tuple[float, float] | None:
        lat, lon = server.get("latitude"), server.get("longitude")
        if lat is not None and lon is not None:
            try:
                return float(lat), float(lon)
            except (TypeError, ValueError):
                pass
        code = str(server.get("country_code") or "").upper()
        if code in COUNTRY_CENTROIDS:
            return COUNTRY_CENTROIDS[code]
        host = self._server_host(server)
        if host:
            found = self.lookup(host)
            if found and "latitude" in found:
                return float(found["latitude"]), float(found["longitude"])
        return None

    @staticmethod
    def _server_host(server: dict) -> str:
        raw = str(server.get("base_url") or "").strip()
        if not raw:
            return ""
        parsed = urlsplit(raw if "://" in raw else f"//{raw}")
        return parsed.hostname or ""

    # ---------- ранжирование ----------

    async def rank_servers(
        self,
        servers: Iterable[dict] | None = None,
        client_ip: str = "",
    ) -> list[dict]:
        """Отсортировать ноды: ближайшая и наименее загруженная — первая."""
        if servers is None:
            from app.db.database import list_servers

            servers = await list_servers()
        items = [dict(server) for server in servers]
        client = self.lookup(client_ip) if client_ip else None
        client_coords = None
        if client and "latitude" in client:
            client_coords = (float(client["latitude"]), float(client["longitude"]))

        ranked: list[tuple[float, int, int, dict]] = []
        for server in items:
            load = max(0, min(100, int(server.get("bandwidth_percent") or 0)))
            coords = self.server_coordinates(server)
            if client_coords and coords:
                distance = haversine_km(*client_coords, *coords)
                score = distance * (1.0 + load / 100.0)
            else:
                # Без GeoIP — только загрузка.
                score = float(load)
            ranked.append((score, load, int(server.get("id") or 0), server))

        ranked.sort(key=lambda item: (item[0], item[1], item[2]))
        return [item[3] for item in ranked]


geo_balancer = GeoBalancer()
