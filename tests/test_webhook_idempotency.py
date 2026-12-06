"""Вебхук ЮKassa: повторное уведомление не выдаёт доступ дважды."""

import asyncio

from aiohttp.test_utils import TestClient, TestServer

from app.web.routes.webhooks import make_webhook_app


async def test_duplicate_payment_succeeded_processed_once():
    calls: list[str] = []
    done = asyncio.Event()

    async def on_succeeded(payment_id: str) -> None:
        calls.append(payment_id)
        done.set()

    app = make_webhook_app("/webhook", on_succeeded, check_ip=False)
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        payload = {
            "type": "notification",
            "event": "payment.succeeded",
            "object": {"id": "12345678-1234-1234-1234-123456789012"},
        }
        first = await client.post("/webhook", json=payload)
        second = await client.post("/webhook", json=payload)
        await asyncio.wait_for(done.wait(), timeout=2)
        await asyncio.sleep(0.05)
    finally:
        await client.close()

    assert first.status == 200 and second.status == 200
    assert calls == ["12345678-1234-1234-1234-123456789012"]
