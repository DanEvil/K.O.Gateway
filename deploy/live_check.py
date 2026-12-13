#!/usr/bin/env python3
"""Живая проверка публичных входов K.O. Gateway.

Запуск: python deploy/live_check.py
Проверяет только то, что видит клиент: здоровье, страницу статуса, манифест
обновления по ABI, дельту и вход в админку.
"""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request

SUB = "https://sub.ko-gateway.ru"
SITE = "https://auth.ko-gateway.ru"
TIMEOUT = 20


def get(url: str, *, headers: dict | None = None) -> tuple[int, bytes, dict]:
    req = urllib.request.Request(url, headers=headers or {"User-Agent": "ko-live-check/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return resp.status, resp.read(), dict(resp.headers)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), dict(exc.headers)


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
    if headers.get("Cache-Control") != "no-store":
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
    if f"abi={abi}" not in data.get("delta_url", ""):
        return f"{abi}: delta_url без abi"
    return None


def check_delta() -> str | None:
    status, body, headers = get(f"{SUB}/api/v1/client/delta?abi=arm64-v8a")
    if status != 200:
        return f"delta {status}"
    if not headers.get("ETag"):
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


def main() -> int:
    checks = [
        ("health", check_health),
        ("status", check_status_page),
        ("manifest arm64", lambda: check_manifest("arm64-v8a", "KOGateway-arm64-v8a.apk")),
        ("manifest v7a", lambda: check_manifest("armeabi-v7a", "KOGateway-armeabi-v7a.apk")),
        ("delta", check_delta),
        ("admin login", check_admin_login),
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
