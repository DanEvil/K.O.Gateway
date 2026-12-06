"""Зеркало баз маршрутизации sing-box (.srs) на своём домене.

Скачивает geoip-ru / geosite-category-ru / geosite-category-ads-all /
geosite-openai при старте и каждые 24 часа, чтобы клиентские конфиги
не зависели от доступности GitHub. Файлы кладутся атомарно и проверяются
по magic-заголовку SRS, чтобы не отдать клиентам HTML-страницу ошибки.
"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

import httpx

log = logging.getLogger(__name__)

RULESETS = ("geoip-ru.srs", "geosite-category-ru.srs",
            "geosite-category-ads-all.srs", "geosite-openai.srs")

SOURCES = {
    "geoip-ru.srs": ("SagerNet/sing-geoip", "geoip-ru.srs"),
    "geosite-category-ru.srs": ("SagerNet/sing-geosite", "geosite-category-ru.srs"),
    "geosite-category-ads-all.srs": ("SagerNet/sing-geosite", "geosite-category-ads-all.srs"),
    "geosite-openai.srs": ("SagerNet/sing-geosite", "geosite-openai.srs"),
}

# GitHub raw часто недоступен из РФ — пробуем зеркала по очереди.
MIRRORS = (
    "https://raw.githubusercontent.com/{repo}/rule-set/{file}",
    "https://cdn.jsdelivr.net/gh/{repo}@rule-set/{file}",
    "https://raw.gitmirror.com/{repo}/rule-set/{file}",
)

RULESET_DIR = Path(__file__).resolve().parent.parent / "web" / "static" / "rulesets"
USER_AGENT = "KOGateway-RulesetUpdater/1.0"


def is_valid_srs(data: bytes) -> bool:
    """SRS = бинарный rule-set sing-box; JSON допускаем как source-формат."""
    if len(data) < 16:
        return False
    if data[:3] == b"SRS":
        return True
    head = data.lstrip()[:1]
    return head == b"{" and b"version" in data[:512]


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(f".{path.name}.tmp")
    temp_path.write_bytes(data)
    os.replace(temp_path, path)


async def download_ruleset(
    client: httpx.AsyncClient,
    filename: str,
    *,
    sources: dict | None = None,
    mirrors: tuple[str, ...] | None = None,
) -> bool:
    sources = sources or SOURCES
    mirrors = mirrors or MIRRORS
    repo, remote_name = sources[filename]
    last_error = ""
    for template in mirrors:
        url = template.format(repo=repo, file=remote_name)
        try:
            response = await client.get(url, timeout=30, follow_redirects=True)
        except httpx.HTTPError as exc:
            last_error = str(exc)
            continue
        if response.status_code != 200:
            last_error = f"HTTP {response.status_code}"
            continue
        data = response.content
        if not is_valid_srs(data):
            last_error = f"invalid SRS payload ({len(data)} bytes)"
            continue
        await asyncio.to_thread(_write_atomic, RULESET_DIR / filename, data)
        log.info("rulesets: %s обновлён (%s байт) из %s", filename, len(data), url)
        return True
    log.error("rulesets: не удалось скачать %s: %s", filename, last_error or "no mirrors")
    return False


async def update_rulesets() -> bool:
    """Скачать все четыре базы. True — если обновились все."""
    RULESET_DIR.mkdir(parents=True, exist_ok=True)
    headers = {"User-Agent": USER_AGENT}
    async with httpx.AsyncClient(headers=headers, timeout=30) as client:
        results = await asyncio.gather(
            *(download_ruleset(client, name) for name in RULESETS),
            return_exceptions=True,
        )
    success = sum(1 for item in results if item is True)
    log.info("rulesets: обновлено %s/%s", success, len(RULESETS))
    return success == len(RULESETS)


async def ruleset_updater_job() -> bool:
    """Job-обёртка для APScheduler."""
    return await update_rulesets()


if __name__ == "__main__":
    asyncio.run(update_rulesets())
