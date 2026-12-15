#!/usr/bin/env python3
"""Живая проверка публичных входов K.O. Gateway.

Запуск: python deploy/live_check.py
Проверяет только то, что видит клиент: здоровье, страницу статуса, манифест
обновления по ABI, дельту и вход в админку.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from urllib.parse import urlparse

SUB = "https://sub.ko-gateway.ru"
SITE = "https://auth.ko-gateway.ru"
TIMEOUT = 20


def get(url: str, *, headers: dict | None = None, timeout: int = TIMEOUT) -> tuple[int, bytes, dict]:
    """GET с обычным ``dict`` заголовков в нижнем регистре.

    Имена заголовков по RFC 7230 регистронезависимы, а uvicorn отдаёт ``Etag``
    вместо ``ETag`` — сверять их напрямую нельзя.
    """
    req = urllib.request.Request(url, headers=headers or {"User-Agent": "ko-live-check/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read(), {k.lower(): v for k, v in resp.headers.items()}
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), {k.lower(): v for k, v in exc.headers.items()}


def fail(message: str) -> int:
    print(f"live gate: FAIL — {message}")
    return 1


def check_health() -> str | None:
    status, body, _ = get(f"{SUB}/health")
    if status != 200:
        return f"/health {status}"
    try:
        payload = json.loads(body)
    except ValueError:
        return "/health не JSON"
    if payload.get("status") != "ok":
        return f"/health status={payload.get('status')}"
    return None


def check_status_page() -> str | None:
    status, body, headers = get(f"{SUB}/status")
    if status != 200:
        return f"/status {status}"
    if headers.get("cache-control") != "no-store":
        return "/status без no-store"
    text = body.decode("utf-8", "replace")
    if "K.O. Gateway — статус" not in text:
        return "/status без заголовка"
    return None


def check_manifest(abi: str, expected_suffix: str) -> str | None:
    url = f"{SUB}/api/v1/client/version?platform=android&build=1&abi={abi}"
    status, body, _ = get(url)
    if status != 200:
        return f"{abi}: version {status}"
    data = json.loads(body)
    if data.get("abi") != abi:
        return f"{abi}: abi={data.get('abi')}"
    if not data.get("download_url", "").endswith(expected_suffix):
        return f"{abi}: download_url={data.get('download_url')}"
    if not data.get("update_available"):
        return f"{abi}: update_available=false"
    if int(data.get("file_size_bytes") or 0) <= 0 or len(data.get("sha256") or "") != 64:
        return f"{abi}: нет размера/хэша"
    apk_code = int(data.get("apk_version_code") or 0)
    latest = int(data.get("latest_build") or 0)
    # Клиент сверяет versionCode скачанного архива с apk_version_code.
    # Манифест, где это число меньше схемы index*1000, отбивает установку.
    if apk_code < 1000:
        return f"{abi}: apk_version_code={apk_code} — не versionCode APK"
    if latest != apk_code:
        return f"{abi}: latest_build={latest} != apk_version_code={apk_code}"
    if f"abi={abi}" not in data.get("delta_url", ""):
        return f"{abi}: delta_url без abi"
    return None


def check_delta() -> str | None:
    # Первый запрос после публикации APK пересобирает контрольный файл —
    # на 140 МБ это десятки секунд, поэтому таймаут здесь отдельный.
    status, body, headers = get(f"{SUB}/api/v1/client/delta?abi=arm64-v8a", timeout=90)
    if status != 200:
        return f"delta {status}"
    if not headers.get("etag"):
        return "delta без ETag"
    if len(body) < 16:
        return "delta пустой"
    return None


def check_admin_login() -> str | None:
    status, body, _ = get(f"{SITE}/admin")
    if status != 200:
        return f"/admin {status}"
    text = body.decode("utf-8", "replace")
    if "/admin/login" not in text:
        return "/admin не показывает форму пароля"
    return None


def check_public_app_port() -> str | None:
    """Приложение не должно отвечать напрямую по HTTP на публичный адрес.

    На хосте uvicorn слушает 8080; наружу его отдаёт только nginx по TLS.
    Если порт виден из интернета, сессии и токены идут открытым текстом.
    """
    host = os.getenv("KO_PUBLIC_HOST", "").strip() or (urlparse(SUB).hostname or "")
    if not host:
        return None
    try:
        status, body, _ = get(f"http://{host}:8080/health", timeout=6)
    except (urllib.error.URLError, OSError):
        return None  # закрыт/отфильтрован — это и нужно
    except Exception:  # noqa: BLE001 — любая сетевая ошибка = порт не отвечает
        return None
    if status == 200 and b'"status"' in body:
        return f"{host}:8080 отвечает по открытому HTTP"
    return None


def main() -> int:
    checks = [
        ("health", check_health),
        ("status", check_status_page),
        ("manifest arm64", lambda: check_manifest("arm64-v8a", "KOGateway-arm64-v8a.apk")),
        ("manifest v7a", lambda: check_manifest("armeabi-v7a", "KOGateway-armeabi-v7a.apk")),
        ("delta", check_delta),
        ("admin login", check_admin_login),
        ("public app port", check_public_app_port),
    ]
    errors = []
    for name, fn in checks:
        try:
            problem = fn()
        except Exception as exc:  # noqa: BLE001 — отчёт должен дойти до конца
            problem = f"{type(exc).__name__}: {exc}"
        if problem:
            errors.append(f"{name}: {problem}")
            print(f"  {name}: FAIL — {problem}")
        else:
            print(f"  {name}: ok")
    if errors:
        print(f"live gate: FAIL — {len(errors)} проверк(и)")
        return 1
    print("live gate passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
