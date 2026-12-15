"""Ограничение перебора кода из письма (6 цифр)."""

from fastapi.exceptions import HTTPException
from fastapi.responses import JSONResponse

from app.web.routes import api_client


class _Redis:
    def __init__(self):
        self._data: dict[str, str] = {}

    async def get(self, key):
        value = self._data.get(key)
        return value.encode() if isinstance(value, str) else value

    async def set(self, key, value, ex=None):
        self._data[key] = value

    async def setex(self, key, ttl, value):
        self._data[key] = value

    async def delete(self, key):
        self._data.pop(key, None)

    async def incr(self, key):
        value = int(self._data.get(key) or 0) + 1
        self._data[key] = str(value)
        return value

    async def expire(self, key, ttl):
        return key in self._data


class _Req:
    def __init__(self, redis):
        class _State:
            def __init__(self, redis):
                self.redis = redis

        class _App:
            def __init__(self, redis):
                self.state = _State(redis)

        self.app = _App(redis)


async def _call(func, *args, **kwargs):
    try:
        return await func(*args, **kwargs)
    except HTTPException as exc:
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)


async def test_otp_code_burns_after_attempt_limit():
    redis = _Redis()
    email = "otp-limit@example.com"
    await redis.setex(f"otp:{email}", 600, "123456")
    req = _Req(redis)
    wrong = api_client.OtpVerifyRequest(email=email, code="000000")

    for _ in range(api_client.OTP_MAX_ATTEMPTS):
        resp = await _call(api_client.otp_verify, wrong, req)
        assert resp.status_code == 401, resp.body
    assert await redis.get(f"otp:{email}") is not None  # код ещё жив

    resp = await _call(api_client.otp_verify, wrong, req)
    assert resp.status_code == 429, resp.body
    # Перебор исчерпал код: нужен новый запрос письма.
    assert await redis.get(f"otp:{email}") is None


async def test_otp_success_clears_attempts(monkeypatch):
    redis = _Redis()
    email = "otp-success@example.com"
    await redis.setex(f"otp:{email}", 600, "654321")
    await redis.setex(f"otp_try:{email}", 900, "3")
    req = _Req(redis)

    async def fake_site_user(email_arg):
        return {"telegram_id": 424242}

    monkeypatch.setattr(api_client.db, "get_site_user_by_email", fake_site_user)

    resp = await _call(
        api_client.otp_verify,
        api_client.OtpVerifyRequest(email=email, code="654321"),
        req,
    )
    assert isinstance(resp, dict), resp
    assert resp.get("ok") is True
    assert resp.get("user_id") == 424242
    assert await redis.get(f"otp:{email}") is None
    assert await redis.get(f"otp_try:{email}") is None
