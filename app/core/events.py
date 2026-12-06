"""Лента системных событий в Redis (system:events), последние 200."""

from __future__ import annotations

import json
import logging
import time

log = logging.getLogger(__name__)

EVENTS_KEY = "system:events"
EVENTS_MAX = 200


async def push_event(redis_client, level: str, text: str, **meta) -> None:
    if redis_client is None:
        return
    payload = {
        "ts": int(time.time()),
        "level": level,
        "text": text,
        **{key: value for key, value in meta.items() if value is not None},
    }
    try:
        pipe = redis_client.pipeline()
        pipe.lpush(EVENTS_KEY, json.dumps(payload, ensure_ascii=False))
        pipe.ltrim(EVENTS_KEY, 0, EVENTS_MAX - 1)
        await pipe.execute()
    except Exception as exc:
        log.debug("push_event failed: %s", exc)


async def list_events(redis_client, limit: int = 50) -> list[dict]:
    if redis_client is None:
        return []
    try:
        raw_items = await redis_client.lrange(EVENTS_KEY, 0, max(0, int(limit) - 1))
    except Exception as exc:
        log.warning("list_events failed: %s", exc)
        return []
    events = []
    for raw in raw_items:
        try:
            text = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
            events.append(json.loads(text))
        except (ValueError, UnicodeDecodeError):
            continue
    return events
