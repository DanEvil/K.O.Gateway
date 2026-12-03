"""Shared security helpers."""

import hmac
import re

from cryptography.fernet import Fernet, InvalidToken

_PAYMENT_ID_RE = re.compile(r"^[0-9a-f][0-9a-f-]{15,63}$", re.IGNORECASE)


def compare_secret(expected: str, supplied: str) -> bool:
    return hmac.compare_digest(expected, supplied)


def is_payment_id(value: object) -> bool:
    return isinstance(value, str) and _PAYMENT_ID_RE.fullmatch(value) is not None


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
