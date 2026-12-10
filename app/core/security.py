"""Shared security helpers."""

import base64
import hashlib
import hmac
import json
import os
import re
import time
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

_PAYMENT_ID_RE = re.compile(r"^[0-9a-f][0-9a-f-]{15,63}$", re.IGNORECASE)


def compare_secret(expected: str, supplied: str) -> bool:
    return hmac.compare_digest(expected, supplied)


def is_payment_id(value: object) -> bool:
    return isinstance(value, str) and _PAYMENT_ID_RE.fullmatch(value) is not None


# ---------- пароли (pbkdf2_hmac, без внешних зависимостей) ----------

_PASSWORD_ITERATIONS = 210_000
_PASSWORD_SALT_BYTES = 32
_PASSWORD_KEY_BYTES = 32


def hash_password(password: str) -> str:
    """Хешировать пароль через PBKDF2-HMAC-SHA256.

    Возвращает строку вида ``pbkdf2_sha256$<salt_b64>$<hash_b64>``.
    """
    salt = hashlib.sha256(os.urandom(_PASSWORD_SALT_BYTES)).digest()
    dk = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, _PASSWORD_ITERATIONS
    )
    return (
        "pbkdf2_sha256$"
        + base64.b64encode(salt).decode("ascii")
        + "$"
        + base64.b64encode(dk).decode("ascii")
    )


def verify_password(plain: str, hashed: str) -> bool:
    """Проверить пароль против хеша, выданного ``hash_password``."""
    try:
        algo, salt_b64, dk_b64 = hashed.split("$")
        if algo != "pbkdf2_sha256":
            return False
        salt = base64.b64decode(salt_b64)
        dk = base64.b64decode(dk_b64)
    except (ValueError, Exception):
        return False
    expected = hashlib.pbkdf2_hmac(
        "sha256", plain.encode("utf-8"), salt, _PASSWORD_ITERATIONS
    )
    return hmac.compare_digest(dk, expected)


# ---------- сессионные токены сайта (HMAC-подписанные, 30 дней) ----------

SESSION_TTL = 86400 * 30  # 30 дней


def _sign_website(payload: dict, secret: str) -> str:
    body = base64.urlsafe_b64encode(
        json.dumps(payload, separators=(",", ":")).encode()
    ).decode().rstrip("=")
    sig = hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest()
    return body + "." + base64.urlsafe_b64encode(sig).decode().rstrip("=")


def create_website_session(user_id: int, secret: str) -> str:
    """Создать сессионный токен сайта (живёт 30 дней)."""
    return _sign_website({"uid": user_id, "exp": int(time.time()) + SESSION_TTL}, secret)


def verify_website_session(token: str, secret: str) -> int | None:
    """Проверить сессионный токен сайта. Вернуть user_id или None."""
    try:
        body, sig = token.split(".", 1)
        expect = base64.urlsafe_b64encode(
            hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest()
        ).decode().rstrip("=")
        if not hmac.compare_digest(expect, sig):
            return None
        payload = json.loads(
            base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
        )
        if payload.get("exp", 0) < time.time():
            return None
        return int(payload["uid"])
    except Exception:
        return None


class DataEncryptor:
    """Fernet encryption for sensitive values stored in the database."""

    def __init__(self, key: str | bytes):
        if isinstance(key, str):
            key = key.encode("ascii")
        if not key:
            raise ValueError("DB_ENCRYPTION_KEY must be configured")
        self._cipher = Fernet(key)

    def encrypt(self, plain_text: str | None) -> str | None:
        if plain_text is None or plain_text == "":
            return plain_text
        if self.decrypt(plain_text) != plain_text:
            return plain_text
        return self._cipher.encrypt(plain_text.encode("utf-8")).decode("ascii")

    def decrypt(self, cipher_text: str | None) -> str | None:
        if cipher_text is None or cipher_text == "":
            return cipher_text
        try:
            return self._cipher.decrypt(cipher_text.encode("ascii")).decode("utf-8")
        except InvalidToken:
            return cipher_text
        except UnicodeEncodeError:
            return cipher_text
