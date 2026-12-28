"""Публичные лёгкие страницы (аварийная оплата)."""

from __future__ import annotations

import asyncio
import base64
import html
import io
import json
import logging
import re
from pathlib import Path
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse

from app.core import config
from app.core.security import verify_website_session
from app.db import database as db
from app.db.database import get_site_user_by_referral_code

log = logging.getLogger(__name__)

router = APIRouter(tags=["pages"])

SOS_PATH = Path(__file__).resolve().parent.parent / "static" / "sos.html"
PS_CONNECT_PATH = Path(__file__).resolve().parent.parent / "static" / "downloads" / "connect.ps1"
APK_PATH = (
    Path(__file__).resolve().parent.parent
    / "static" / "downloads" / "KOGateway-arm64-v8a.apk"
)
# 32-битная сборка для Android TV и приставок на armeabi-v7a: на таких
# устройствах arm64-APK не ставится («Приложение не установлено»).
TV_APK_PATH = (
    Path(__file__).resolve().parent.parent
    / "static" / "downloads" / "KOGateway-armeabi-v7a.apk"
)
# Универсальная сборка: все ABI в одном файле, для устройств, где не угадать
# разрядность (старые приставки, китайские TV-боксы, планшеты).
UNIVERSAL_APK_PATH = (
    Path(__file__).resolve().parent.parent
    / "static" / "downloads" / "KOGateway-universal.apk"
)
WINDOWS_ZIP_PATH = (
    Path(__file__).resolve().parent.parent
    / "static" / "downloads" / "KOGateway-Windows.zip"
)
WINDOWS_EXE_PATH = WINDOWS_ZIP_PATH.with_name("KOGateway.exe")
WINDOWS_SETUP_PATH = WINDOWS_ZIP_PATH.with_name("KOGateway-Setup.exe")
SINGBOX_CORE_PATH = WINDOWS_ZIP_PATH.with_name("sing-box-windows-amd64.zip")
WINDOWS_EXE_MEDIA_TYPE = "application/vnd.microsoft.portable-executable"
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
_REF_RE = re.compile(r"^[A-Za-z0-9_-]{4,32}$")
MAX_SOS_BYTES = 15 * 1024
REF_COOKIE_MAX_AGE = 30 * 86400
REF_COOKIE_NAME = "ref_code"


def _ps_base() -> str:
    """Активный домен для connect.ps1: подписки, затем сайт."""
    getter = getattr(config, "get_active_sub_domain", None)
    raw = str(getter() or "") if callable(getter) else ""
    raw = (raw or config.SUB_DOMAIN or config.SITE_URL or "").strip().rstrip("/")
    if raw and not raw.startswith(("http://", "https://")):
        raw = "https://" + raw
    return raw


@router.get("/static/downloads/connect.ps1", include_in_schema=False)
async def connect_ps1() -> PlainTextResponse:
    """Отдаём скрипт с подставленным актуальным доменом (шаблон на диске)."""
    template = PS_CONNECT_PATH.read_text(encoding="utf-8")
    base = _ps_base()
    body = template.replace("__PS_BASE__", base) if base else template
    return PlainTextResponse(
        body,
        media_type="text/plain; charset=utf-8",
        headers={
            "Cache-Control": "no-cache, must-revalidate",
            "Content-Disposition": 'inline; filename="connect.ps1"',
        },
    )


@router.get("/r/{ref_code}", include_in_schema=False, response_model=None)
async def referral_shortlink(
    ref_code: str,
    to: str = Query(default="", max_length=16),
) -> HTMLResponse | RedirectResponse:
    """Короткая реферальная ссылка: cookie ref_code + переход на регистрацию."""
    code = (ref_code or "").strip()
    if not _REF_RE.fullmatch(code):
        return _referral_error()
    referrer = await get_site_user_by_referral_code(code)
    if not referrer:
        return _referral_error()

    target = "/register"
    miniapp = (getattr(config, "MINIAPP_URL", "") or "").strip().rstrip("/")
    if to.lower() in {"miniapp", "tg", "telegram"} and miniapp:
        target = f"{miniapp}/?{urlencode({'ref_code': code})}"

    response = RedirectResponse(target, status_code=302)
    response.set_cookie(
        REF_COOKIE_NAME,
        code,
        max_age=REF_COOKIE_MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=bool(getattr(config, "WEB_COOKIE_SECURE", True)),
        path="/",
    )
    return response


def _referral_error() -> HTMLResponse:
    body = """<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Реферальная ссылка</title>
<style>
body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;
background:#0b0f14;color:#e8eef5;font-family:system-ui,-apple-system,Segoe UI,sans-serif}
.card{max-width:420px;padding:32px;text-align:center}
h1{margin:0 0 12px;font-size:22px}
.err{color:#f2a4a4}
a{display:inline-block;margin-top:18px;padding:12px 20px;border-radius:10px;
background:#2f81f7;color:#fff;text-decoration:none}
</style><link rel="stylesheet" href="/static/tv.css?v=20261213b"><script src="/static/tv.js?v=20261213b"></script></head><body><div class="card"><h1>Ссылка не найдена</h1>
<p class="err">Реферальный код не существует или устарел.</p>
<a href="/register">Зарегистрироваться</a></div></body></html>"""
    return HTMLResponse(body, status_code=404)


@router.get("/sos", include_in_schema=False)
async def sos_page(token: str = Query(default="", max_length=128)) -> HTMLResponse:
    """Самодостаточная страница <15 КБ: оплата по токену и APK, без CDN."""
    template = SOS_PATH.read_text(encoding="utf-8")
    safe_token = token if _TOKEN_RE.fullmatch(token or "") else ""
    body = template.replace("__TOKEN__", html.escape(safe_token, quote=True))
    if len(body.encode("utf-8")) > MAX_SOS_BYTES:
        log.error("sos: страница превысила %s байт", MAX_SOS_BYTES)
    return HTMLResponse(
        body,
        headers={
            "Cache-Control": "public, max-age=300",
            "X-Robots-Tag": "noindex, nofollow",
        },
    )


DOWNLOAD_TEMPLATE = """<!doctype html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#090D16">
<title>Установка доступа — K.O. Gateway</title>
<style>
:root{color-scheme:dark}
*{box-sizing:border-box}
body{margin:0;background:radial-gradient(700px 340px at 50% -12%,rgba(224,30,43,.17),transparent 62%),#090D16;color:#f5f5f7;font:16px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;-webkit-font-smoothing:antialiased}
.wrap{max-width:520px;margin:0 auto;padding:26px 18px 56px}
.brand{display:flex;align-items:center;gap:10px;padding:0 0 20px;font-size:15px;font-weight:700;letter-spacing:-.02em}
.brand i{display:grid;place-items:center;width:34px;height:34px;border-radius:11px;background:linear-gradient(160deg,#ef2434,#a50f19);font-style:normal;font-size:11px;font-weight:800;color:#fff}
.card{background:linear-gradient(180deg,#182136,#131a2a);border:1px solid rgba(255,255,255,.07);border-radius:20px;padding:20px;margin-bottom:14px;box-shadow:0 18px 40px -26px rgba(0,0,0,.95)}
h1{font-size:19px;letter-spacing:-.02em;margin:0 0 8px}
p{color:#8b8b95;margin:0 0 14px;font-size:13.5px}
a.btn,button.btn{display:block;width:100%;font:inherit;cursor:pointer;text-align:center;padding:14px 18px;border:1px solid transparent;border-radius:14px;background:linear-gradient(180deg,#ef2434,#c2141f);color:#fff;text-decoration:none;font-size:14.5px;font-weight:650;margin-bottom:10px;box-shadow:0 12px 26px -16px rgba(224,30,43,.9)}
a.ghost,button.ghost{background:rgba(255,255,255,.055);border-color:rgba(255,255,255,.12);color:#f5f5f7;font-weight:600;box-shadow:none}
code{color:#ff7a84;word-break:break-all;font-size:12.5px;font-family:ui-monospace,"SF Mono",Consolas,monospace}
.mono{margin:10px 0 0;padding:12px;border-radius:12px;background:rgba(0,0,0,.32);
border:1px solid rgba(255,255,255,.07);word-break:break-all;font-size:11.5px;line-height:1.45}
.apk-meta{color:#8b8b95;font-size:11.5px;margin:-2px 0 12px;text-align:center}
.tag{display:inline-block;padding:3px 9px;border-radius:999px;background:rgba(224,30,43,.14);color:#ff7a84;font-size:10px;font-weight:700;letter-spacing:.06em;text-transform:uppercase;margin-bottom:10px}
.tv-only{display:none}
html.tv .tv-only{display:block}
html.tv .tv-step{margin:0 0 10px;font-size:14.5px;line-height:1.6;color:#cfcfd6}
html.tv .tv-step b{color:#ff7a84}
</style><link rel="stylesheet" href="/static/tv.css?v=20261213b"><script src="/static/tv.js?v=20261213b"></script></head><body><div class="wrap">
<div class="brand"><i>K.O.</i>K.O. Gateway</div>
<div class="card tv-only"><span class="tag">Телевизор</span><h1>Установка на Android TV</h1>
<p class="tv-step">Приложение K.O. Gateway для телевизора управляется пультом, QR-сопряжение поддерживается. Для приставок и телевизоров берите <b>32-битную сборку</b> — она ставится на любую модель.</p>
<a class="btn" href="/download/tv" download>Скачать K.O. Gateway для телевизора (.apk)</a>
<p class="apk-meta">__TV_APK_META__</p>
<p class="tv-step">Если телевизор новый и на <b>arm64</b>, подойдёт обычная сборка: <a href="/download/apk" download>K.O. Gateway (.apk)</a>.</p>
<a class="btn ghost" href="/download/universal" download>Универсальная сборка (все процессоры)</a>
<p class="apk-meta">__UNIVERSAL_APK_META__</p>
<p class="tv-step"><b>1.</b> Откройте этот адрес в браузере телевизора и нажмите кнопку выше.</p>
<p class="tv-step"><b>2.</b> Разрешите установку из неизвестного источника для браузера, когда телевизор спросит.</p>
<p class="tv-step"><b>3.</b> Запустите K.O. Gateway на телевизоре и отсканируйте QR с телефона — подписка перенесётся сама.</p>
</div>
<div class="card" id="android"><span class="tag">Android</span><h1>Android</h1>
<p>Основная сборка — 64-битная, подходит почти всем телефонам. Если установка заканчивается надписью «Приложение не установлено», берите 32-битную или универсальную: универсальная содержит все процессоры сразу.</p>
<a class="btn" href="/download/apk" download>Скачать K.O. Gateway (.apk)</a>
<p class="apk-meta">__APK_META__</p>
<a class="btn ghost" href="/download/universal" download>Универсальный APK (все процессоры)</a>
<p class="apk-meta">__UNIVERSAL_APK_META__</p>
<a class="btn ghost" href="/download/tv" download>32-битная сборка (Android TV и приставки)</a>
<p class="apk-meta">__TV_APK_META__</p>
</div>
<div class="card"><span class="tag">Доступ</span><h1>Доступ без Telegram</h1>
__KEY_LINE__
<a class="btn" href="__CONNECT__">Подключить в приложении</a>
<a class="btn ghost" href="/download/apk" download>Скачать K.O. Gateway (.apk)</a>
<p class="apk-meta">__APK_META__</p>
<a class="btn ghost" href="__SOS__">Оплатить или продлить</a>
</div>
<div class="card"><span class="tag">Обязательно</span><h1>🔑 Вход в VK</h1>
<p>VK отключил анонимный вход в звонки. <b>Сначала войдите в VK — без этого WDTT не подключится.</b></p>
<p><b>Android:</b> «Лаборатория аккаунтов» → «Привязать аккаунт VK» → войдите и дождитесь «Аккаунт VK привязан».</p>
<p><b>iOS:</b> Settings → VK Account Auth → «Use VK account (cookie) auth» → «Log in to VK…» → Session должна стать Active.</p>
<p><b>Windows:</b> в K.O. Gateway нажмите кнопку VK в левом меню и войдите — плашка покажет «Режим: cookies».</p>
</div>
<div class="card"><h1>📲 iPhone / iPad</h1>
__IOS_BLOCK__</div>
<div class="card"><h1>🪟 Windows</h1>
<p>K.O. Gateway для Windows — приложение на Rust с тем же туннелем и QR-привязкой. Скачайте установщик <code>KOGateway-Setup.exe</code>, запустите его — ярлык появится в меню «Пуск». Режим по умолчанию — системный прокси без прав администратора, TUN включается отдельно.</p>
__ZIP_BUTTON__
<p class="apk-meta">__ZIP_META__</p>
<a class="btn ghost" href="/pair">Подключить Windows по QR с телефона</a>
</div>
<div class="card"><h1>Linux</h1>
<p>Импортируйте ссылку подписки в sing-box или Hiddify из менеджера пакетов.</p></div>
</div>
<script>
document.addEventListener('click', function(e) {
  var el = e.target.closest('[data-copy]');
  if (el && navigator.clipboard) navigator.clipboard.writeText(el.getAttribute('data-copy'));
});
</script>
</body></html>"""


def _zip_button() -> str:
    """Кнопка скачивания Windows-клиента одним .exe (или честная заглушка)."""
    return (
        '<a class="btn" href="/download/windows/exe" download>'
        "Скачать установщик K.O. Gateway для Windows (.exe)</a>"
    )


def _windows_artifact() -> Path:
    """Установщик, если он загружен; иначе распакованный из архива KOGateway.exe."""
    try:
        if WINDOWS_SETUP_PATH.exists() and WINDOWS_SETUP_PATH.stat().st_size > 0:
            return WINDOWS_SETUP_PATH
    except OSError:
        pass
    return _ensure_windows_exe()


def _ensure_windows_exe() -> Path:
    """Достать KOGateway.exe из архива: на сайте отдаём один файл.

    Архив приходит из CI, exe внутри него свежий; распаковываем лениво и
    только если exe старше архива, чтобы обновление zip подхватывалось само.
    """
    try:
        zip_mtime = WINDOWS_ZIP_PATH.stat().st_mtime
    except OSError:
        return WINDOWS_EXE_PATH
    try:
        if WINDOWS_EXE_PATH.exists() and WINDOWS_EXE_PATH.stat().st_mtime >= zip_mtime:
            return WINDOWS_EXE_PATH
        import zipfile

        with zipfile.ZipFile(WINDOWS_ZIP_PATH) as archive:
            member = next(
                (name for name in archive.namelist() if name.lower().endswith("kogateway.exe")),
                "",
            )
            if not member:
                return WINDOWS_EXE_PATH
            data = archive.read(member)
        tmp = WINDOWS_EXE_PATH.with_name(WINDOWS_EXE_PATH.name + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(WINDOWS_EXE_PATH)
    except Exception as exc:  # архив может быть недокачан — страница не падает
        log.debug("windows exe: распаковка не удалась: %s", exc)
    return WINDOWS_EXE_PATH


def _zip_meta() -> str:
    """Размер установщика Windows-клиента; честно сообщает, если файла нет."""
    try:
        path = _windows_artifact()
        size = path.stat().st_size
    except OSError:
        return "Файл ещё не загружен на сервер — загрузите его через админку."
    if size <= 0:
        return "Файл ещё не загружен на сервер — загрузите его через админку."
    if path.name.lower().endswith("setup.exe"):
        return (
            f"{size / (1024 * 1024):.1f} МиБ · установка без прав администратора → "
            "ярлык в меню «Пуск», затем вставьте ссылку подписки"
        )
    return (
        f"{size / (1024 * 1024):.1f} МиБ · один файл, запускается сразу → "
        "вставьте ссылку подписки"
    )


def _apk_meta(path: Path | None = None) -> str:
    """Размер APK и короткая инструкция; честно сообщает, если файл ещё не залит."""
    try:
        size = (path or APK_PATH).stat().st_size
    except OSError:
        return "APK ещё не загружен на сервер — загрузите его через админку."
    if size <= 0:
        return "APK ещё не загружен на сервер — загрузите его через админку."
    return (
        f"{size / (1024 * 1024):.1f} МиБ · установка: скачать → "
        "разрешить установку из этого источника → открыть"
    )


APK_NAME = "KOGateway-arm64-v8a.apk"
TV_APK_NAME = "KOGateway-armeabi-v7a.apk"
UNIVERSAL_APK_NAME = "KOGateway-universal.apk"
APK_MEDIA_TYPE = "application/vnd.android.package-archive"
WINDOWS_ZIP_NAME = "KOGateway-Windows.zip"


async def _customer_sub_token(customer_id: int) -> str:
    """sub_token строки customers по id подписки (telegram_id или псевдо-id)."""
    try:
        async with db.conn() as conn:
            cur = await conn.execute(
                "SELECT sub_token FROM customers WHERE telegram_id = ?", (int(customer_id),)
            )
            row = await cur.fetchone()
    except Exception:
        log.exception("download: sub_token пользователя не прочитан")
        return ""
    token = str(dict(row).get("sub_token") or "") if row else ""
    return token if _TOKEN_RE.fullmatch(token) else ""


async def _session_sub_token(request: Request | None) -> str:
    """sub_token из cookie сессии: личная ссылка работает и без ?token=.

    Кабинет сайта ставит ``session_id`` (redis-сессия site_sessions), Mini App
    и JSON-API — ``ksid`` (HMAC). Пустая или чужая cookie не даёт ничего.
    """
    if request is None:
        return ""
    try:
        cookies = request.cookies
    except Exception:
        return ""
    sid = (cookies.get("session_id") or "").strip()
    if sid:
        try:
            session = await db.get_site_session(sid)
        except Exception:
            log.exception("download: сессию кабинета проверить не удалось")
            session = None
        if session:
            # Тот же id, что и у подписки в кабинете: telegram_id либо
            # отрицательный site_user_id, если Telegram ещё не привязан.
            tg = session.get("telegram_id")
            uid = int(tg) if tg else -abs(int(session.get("site_user_id") or 0))
            if uid:
                token = await _customer_sub_token(uid)
                if token:
                    return token
    ksid = (cookies.get("ksid") or "").strip()
    if not ksid:
        return ""
    try:
        uid = verify_website_session(ksid, config.TELEGRAM_TOKEN)
    except Exception:
        log.exception("download: сессию Mini App проверить не удалось")
        return ""
    if uid is None:
        return ""
    from app.services.account_identity import resolve_canonical_uid

    resolved = await resolve_canonical_uid(int(uid))
    if resolved is None:
        return ""
    return await _customer_sub_token(int(resolved))



def _binary_response(path: Path, media_type: str, filename: str) -> FileResponse:
    """Файл как вложение: вебвью и мобильные браузеры сохраняют бинарь, не HTML."""
    if not path.exists() or path.stat().st_size <= 0:
        raise HTTPException(status_code=404, detail="Файл ещё не загружен на сервер")
    return FileResponse(
        path,
        media_type=media_type,
        filename=filename,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "public, max-age=3600",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.api_route("/download/apk", methods=["GET", "HEAD"], include_in_schema=False)
async def download_apk() -> FileResponse:
    """APK K.O. Gateway с MIME application/vnd.android.package-archive."""
    return _binary_response(APK_PATH, APK_MEDIA_TYPE, APK_NAME)


@router.api_route("/download/tv", methods=["GET", "HEAD"], include_in_schema=False)
async def download_tv_apk() -> FileResponse:
    """32-битная сборка для Android TV (armeabi-v7a): ставится на любую приставку."""
    return _binary_response(TV_APK_PATH, APK_MEDIA_TYPE, TV_APK_NAME)


@router.api_route("/download/universal", methods=["GET", "HEAD"], include_in_schema=False)
async def download_universal_apk() -> FileResponse:
    """Универсальная сборка: все ABI сразу, если разрядность устройства неизвестна."""
    return _binary_response(UNIVERSAL_APK_PATH, APK_MEDIA_TYPE, UNIVERSAL_APK_NAME)


@router.api_route("/download/windows", methods=["GET", "HEAD"], include_in_schema=False)
async def download_windows() -> FileResponse:
    """Windows-сборка архивом: MIME application/zip + attachment."""
    return _binary_response(WINDOWS_ZIP_PATH, "application/zip", WINDOWS_ZIP_NAME)


@router.api_route("/download/windows/exe", methods=["GET", "HEAD"], include_in_schema=False)
async def download_windows_exe() -> FileResponse:
    """K.O. Gateway для Windows одним исполняемым файлом: установщик из CI."""
    path = await asyncio.to_thread(_windows_artifact)
    return _binary_response(path, WINDOWS_EXE_MEDIA_TYPE, path.name)


@router.api_route("/download/windows/core", methods=["GET", "HEAD"], include_in_schema=False)
async def download_windows_core() -> FileResponse:
    """Ядро sing-box для Windows-клиента: зеркало на своём домене вместо GitHub."""
    return _binary_response(SINGBOX_CORE_PATH, "application/zip", "sing-box-windows-amd64.zip")


def _qr_data_url(text: str) -> str:
    """PNG QR как data URL; без картинки страница остаётся рабочей."""
    if not text:
        return ""
    try:
        import qrcode

        buffer = io.BytesIO()
        qrcode.make(text, box_size=8, border=3).save(buffer, format="PNG")
        return "data:image/png;base64," + base64.b64encode(
            buffer.getvalue()
        ).decode("ascii")
    except Exception as exc:
        log.warning("download: QR не нарисован: %s", exc)
        return ""


@router.get("/download", include_in_schema=False)
async def download_page(
    request: Request,
    token: str = Query(default="", max_length=128),
) -> HTMLResponse:
    """Публичная страница установки: клиенты, вход в VK, аварийная оплата."""
    safe_token = token if _TOKEN_RE.fullmatch(token or "") else ""
    if not safe_token:
        safe_token = await _session_sub_token(request)
    if config.APP_IOS_KOGATEWAY_URL.strip():
        ios_app_btn = (
            '<a class="btn" href="'
            + html.escape(config.APP_IOS_KOGATEWAY_URL.strip(), quote=True)
            + '" target="_blank" rel="noopener">Скачать K.O. Gateway для iOS</a>'
        )
    else:
        ios_app_btn = ""
    # iOS: основной клиент — VK Turn Proxy из TestFlight, сервер добавляет
    # кнопка wdtt:// на странице подключения. Сборка K.O. Gateway — бонус.
    ios_install_btn = ""
    if (getattr(config, "APP_IOS_VKTURN_URL", "") or "").strip():
        ios_install_btn = (
            '<a class="btn" href="'
            + html.escape(config.APP_IOS_VKTURN_URL.strip(), quote=True)
            + '" target="_blank" rel="noopener">Установить VK Turn Proxy '
            "(TestFlight)</a>"
        )
    ios_testflight_note = ""
    if (getattr(config, "APP_IOS_TESTFLIGHT_URL", "") or "").strip():
        ios_testflight_note = (
            '<p class="apk-meta">Нужен TestFlight из App Store: '
            '<a href="'
            + html.escape(config.APP_IOS_TESTFLIGHT_URL.strip(), quote=True)
            + '" target="_blank" rel="noopener" style="color:#ff7a84">'
            "установить TestFlight</a>. Затем вернитесь и нажмите кнопку выше.</p>"
        )
    happ_btn = ""
    if safe_token:
        base = _ps_base()
        happ_url = f"{base}/happ/{safe_token}" if base else f"/happ/{safe_token}"
        # На iPhone Happ добавляет подписку только по happ://crypt5-ссылке;
        # API шифрования может быть недоступен — тогда остаётся копирование
        # ссылки /happ/{token} и QR как запасной путь.
        happ_deep = ""
        if base:
            from app.web.routes.subscriptions import _happ_crypt_link

            happ_deep = await _happ_crypt_link(happ_url)
        deep_btn = (
            '<a class="btn" href="'
            + html.escape(happ_deep, quote=True)
            + '">⚡ Открыть подписку в Happ</a>'
            if happ_deep.startswith("happ://")
            else ""
        )
        esc_url = html.escape(happ_url, quote=True)
        qr = _qr_data_url(happ_url)
        qr_html = (
            '<div style="margin:12px auto 4px;width:max-content;max-width:100%;'
            'background:#fff;border-radius:14px;padding:10px">'
            '<img alt="QR: Happ (XDRIVE + VLESS)" src="'
            + qr
            + '" style="display:block;width:190px;height:190px"></div>'
            if qr
            else ""
        )
        happ_btn = (
            deep_btn
            + '<button class="btn ghost" type="button" data-copy="'
            + esc_url
            + '">Happ (XDRIVE + VLESS) — скопировать ссылку</button>'
            + qr_html
            + '<p class="apk-meta">Для Happ/Xray: импортируйте ссылку или QR '
            "как JSON-профили XDRIVE и VLESS.</p>"
        )
    ios_block = (
        "<p>VK Turn Proxy — клиент iPhone на движке WDTT: сервер добавляется "
        "одним нажатием, вручную ключ вставлять не нужно.</p>"
        + ios_install_btn
        + ios_testflight_note
        + ios_app_btn
        + happ_btn
        + '<a class="btn ghost" href="__CONNECT__">Подключить на iPhone '
        "(WDTT)</a>"
    )
    # Без токена личных ссылок нет: /connect/ без токена отдаёт 404, поэтому
    # кнопки ведут на вход, а вместо пустого ключа показывается подсказка.
    if safe_token:
        key_line = (
            '<p style="margin:0 0 6px">Доступ готов: нажмите «Подключить в '
            "приложении» — ключ подставится сам, вручную его вводить не нужно.</p>"
        )
        connect_href = html.escape(f"/connect/{safe_token}", quote=True)
        sos_href = html.escape(f"/sos?token={safe_token}", quote=True)
    else:
        key_line = (
            '<p>Персональный ключ выдаётся после входа: откройте бота в '
            "Telegram или войдите на сайте — на своей странице доступа "
            "кнопки ниже станут активными.</p>"
        )
        connect_href = "/"
        sos_href = "/"
    body = (
        DOWNLOAD_TEMPLATE
        .replace("__APK_META__", html.escape(_apk_meta()))
        .replace("__TV_APK_META__", html.escape(_apk_meta(TV_APK_PATH)))
        .replace("__UNIVERSAL_APK_META__", html.escape(_apk_meta(UNIVERSAL_APK_PATH)))
        .replace("__ZIP_BUTTON__", _zip_button())
        .replace("__ZIP_META__", html.escape(_zip_meta()))
        .replace("__IOS_BLOCK__", ios_block)
        .replace("__KEY_LINE__", key_line)
        .replace("__CONNECT__", connect_href)
        .replace("__SOS__", sos_href)
    )
    return HTMLResponse(
        body,
        headers={
            "Cache-Control": "private, max-age=60",
            "X-Robots-Tag": "noindex, nofollow",
        },
    )


LEGAL_TEMPLATE = """<!doctype html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#090D16">
<title>__TITLE__ — K.O. Gateway</title>
<style>
:root{color-scheme:dark}
*{box-sizing:border-box}
body{margin:0;background:radial-gradient(760px 360px at 50% -14%,rgba(224,30,43,.16),transparent 62%),#090D16;color:#f4f5f8;font:16px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;-webkit-font-smoothing:antialiased}
.wrap{max-width:680px;margin:0 auto;padding:26px 18px 64px}
.brand{display:flex;align-items:center;gap:10px;padding:0 0 18px;font-size:15px;font-weight:700;letter-spacing:-.02em}
.brand i{display:grid;place-items:center;width:34px;height:34px;border-radius:11px;background:linear-gradient(160deg,#ef2434,#a50f19);font-style:normal;font-size:11px;font-weight:800;color:#fff}
.brand a{color:inherit;text-decoration:none}
.card{background:linear-gradient(180deg,rgba(24,28,42,.82),rgba(17,20,32,.92));border:1px solid rgba(255,255,255,.07);border-radius:20px;padding:22px;margin-bottom:14px;-webkit-backdrop-filter:blur(14px) saturate(140%);backdrop-filter:blur(14px) saturate(140%);box-shadow:0 18px 40px -26px rgba(0,0,0,.95)}
h1{font-size:20px;letter-spacing:-.02em;margin:0 0 12px}
h2{font-size:14.5px;letter-spacing:-.01em;margin:20px 0 8px;color:#ff8a93}
p,li{color:#a3a6b4;font-size:13.5px;margin:0 0 10px}
ul{padding-left:18px}
a{color:#ff8a93}
.muted{color:#6f7386;font-size:11.5px}
</style><link rel="stylesheet" href="/static/tv.css?v=20261213b"><script src="/static/tv.js?v=20261213b"></script></head><body><div class="wrap">
<div class="brand"><i>K.O.</i><a href="/">K.O. Gateway</a></div>
<div class="card">__BODY__</div>
<div class="card"><p class="muted">Редакция от 7 декабря 2026 года. K.O. Gateway · поддержка через Telegram-бот.</p></div>
</div></body></html>"""


TERMS_BODY = """<h1>Пользовательское соглашение</h1>
<p>Настоящее соглашение регулирует использование сервиса K.O. Gateway — доступа к сети через протоколы обхода ограничений, панели управления подпиской и клиентских приложений.</p>
<h2>1. Предмет</h2>
<p>Сервис предоставляет доступ к серверным мощностям и клиентскому программному обеспечению. Сервис не хранит историю посещённых сайтов и не анализирует содержимое трафика.</p>
<h2>2. Аккаунт</h2>
<ul>
<li>Доступ персональный. Передача ключа третьим лицам сверх лимита устройств тарифа не допускается.</li>
<li>Количество одновременных устройств определяется тарифом. Лимит можно расширить в разделе «Тарифы».</li>
<li>Подписка активируется автоматически после подтверждения оплаты.</li>
</ul>
<h2>3. Оплата и возврат</h2>
<ul>
<li>Оплата проходит через ЮKassa (СБП, карты) либо криптоплатёжный шлюз.</li>
<li>Неиспользованный остаток срока возвращается пропорционально при обращении в поддержку в течение 24 часов после оплаты.</li>
<li>Автопродление отключается в разделе «Тарифы» в любой момент.</li>
</ul>
<h2>4. Ограничения</h2>
<p>Запрещается использовать сервис для рассылки массового спама, сетевых атак, распространения материалов, запрещённых законодательством юрисдикции пользователя. При выявлении таких действий доступ блокируется без возврата средств.</p>
<h2>5. Ответственность</h2>
<p>Сервис предоставляется «как есть». Мы обеспечиваем бесперебойную работу по мере возможности, но не гарантируем отсутствие кратковременных перерывов при обновлении инфраструктуры. Компенсация дней начисляется при простоях более 12 часов.</p>
<h2>6. Изменения</h2>
<p>Актуальная редакция всегда доступна по адресу <a href="/terms">/terms</a>. Продолжение использования сервиса после публикации новой редакции означает согласие с ней.</p>"""


PRIVACY_BODY = """<h1>Политика конфиденциальности</h1>
<p>Мы собираем минимум данных, необходимых для работы подписки, и не продаём их третьим лицам.</p>
<h2>1. Какие данные храним</h2>
<ul>
<li>Telegram ID либо email — для входа и восстановления доступа.</li>
<li>Срок подписки, тариф, лимит устройств, дата согласия с офертой.</li>
<li>Хеши идентификаторов устройств (HWID) — только для подсчёта лимита, без обратного восстановления.</li>
<li>Идентификатор платёжной операции — для сверки с платёжным шлюзом.</li>
</ul>
<h2>2. Какие данные не храним</h2>
<ul>
<li>Историю посещённых сайтов и DNS-запросы.</li>
<li>Содержимое трафика — оно не расшифровывается на сервере.</li>
<li>Номера банковских карт — они остаются на стороне ЮKassa.</li>
</ul>
<h2>3. Push-уведомления</h2>
<p>Подписка на экстренные уведомления хранит только технический endpoint браузера и ключи шифрования push-сообщений. Отключить можно в любой момент в приложении или настройках браузера.</p>
<h2>4. Сроки хранения</h2>
<p>Данные аккаунта удаляются сразу после удаления аккаунта в приложении. Обезличенная статистика платежей хранится 3 года в соответствии с требованиями бухгалтерского учёта.</p>
<h2>5. Контакты</h2>
<p>Запрос на удаление или выгрузку данных — через Telegram-бот поддержки. Срок ответа — до 10 рабочих дней.</p>"""


def _legal_page(title: str, body: str) -> HTMLResponse:
    page = (
        LEGAL_TEMPLATE
        .replace("__TITLE__", html.escape(title))
        .replace("__BODY__", body)
    )
    return HTMLResponse(
        page,
        headers={
            "Cache-Control": "public, max-age=3600",
            "X-Robots-Tag": "index, follow",
        },
    )


PAIR_PAGE = """<!doctype html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Подключение компьютера — K.O. Gateway</title>
<style>
:root{color-scheme:dark}
body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;
background:#0b0d10;color:#e8eaed;font:16px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
.card{width:min(92vw,460px);background:#14181f;border:1px solid #232a35;border-radius:18px;
padding:28px 24px;text-align:center;box-shadow:0 18px 60px rgba(0,0,0,.45)}
h1{font-size:22px;margin:0 0 6px}
p{margin:0 0 14px;color:#a9b1bd;font-size:15px}
.qr{background:#fff;border-radius:14px;padding:12px;display:inline-block}
.qr img{display:block;width:min(72vw,320px);height:auto}
.status{margin-top:14px;font-size:14px;color:#8f98a6}
.link{word-break:break-all;background:#0f1319;border:1px solid #232a35;border-radius:10px;
padding:10px;margin:10px 0;font:13px/1.45 ui-monospace,Consolas,monospace;color:#cbd5e1;text-align:left}
.b{display:block;width:100%;box-sizing:border-box;margin:10px 0 0;padding:12px 16px;border-radius:10px;
border:1px solid #2d3748;background:#1b2130;color:#e8eaed;font:inherit;cursor:pointer}
.b.primary{background:#2563eb;border-color:#2563eb}
.b:focus{outline:2px solid #6ea8fe;outline-offset:2px}
[hidden]{display:none!important}
.done{font-size:15px;color:#7ee2a8;margin-top:10px}
</style><link rel="stylesheet" href="/static/tv.css?v=20261213b"><script src="/static/tv.js?v=20261213b"></script></head><body>
<div class="card">
<h1>Подключение компьютера</h1>
<p>Отсканируйте код приложением K.O. Gateway на телефоне.</p>
<div class="qr"><img alt="QR" src="data:image/png;base64,__QR__"></div>
<div class="status" id="st">Ждём телефон…</div>
<div id="ok" hidden>
<div class="done">Подключено. Ссылка подписки для Windows:</div>
<div class="link" id="win"></div>
<button class="b primary" id="copy">Скопировать ссылку</button>
<a class="b" href="/download">Скачать клиент для Windows</a>
<div class="link" id="and"></div>
</div>
</div>
<script>
const ID=__ID__, SECRET=__SECRET__;
const st=document.getElementById('st'), ok=document.getElementById('ok');
const winEl=document.getElementById('win'), andEl=document.getElementById('and');
function stop(msg){ st.textContent=msg; }
async function poll(){
  let data=null;
  try{
    const r=await fetch('/api/v1/pair/status?id='+encodeURIComponent(ID)+'&secret='+encodeURIComponent(SECRET),{cache:'no-store'});
    data=await r.json();
  }catch(e){ setTimeout(poll,2500); return; }
  if(!data) return;
  if(data.status==='ready'){
    const urls=data.urls||{};
    winEl.textContent=urls.windows||'';
    andEl.textContent=urls.android||'';
    ok.hidden=false; stop('Готово');
    return;
  }
  if(data.status==='expired'){ stop('Код истёк. Обновите страницу.'); return; }
  setTimeout(poll,2000);
}
document.getElementById('copy').addEventListener('click',async()=>{
  try{ await navigator.clipboard.writeText(winEl.textContent); st.textContent='Ссылка скопирована'; }
  catch(e){ st.textContent='Скопируйте ссылку вручную'; }
});
poll();
</script>
</body></html>"""


@router.get("/pair", include_in_schema=False)
async def pair_page(request: Request) -> HTMLResponse:
    """Windows или любой другой экран: показывает код, телефон его сканирует и отдаёт подписку."""
    from app.web.routes import pairing

    data = await pairing.create_pair(request)
    try:
        import qrcode

        buffer = io.BytesIO()
        qrcode.make(data["pair_url"], box_size=8, border=3).save(buffer, format="PNG")
        qr = base64.b64encode(buffer.getvalue()).decode("ascii")
    except Exception as exc:  # без картинки страница остаётся рабочей
        log.warning("pair: QR не нарисован: %s", exc)
        qr = ""
    page = (
        PAIR_PAGE.replace("__QR__", qr)
        .replace("__ID__", json.dumps(data["id"]))
        .replace("__SECRET__", json.dumps(data["secret"]))
    )
    return HTMLResponse(
        page,
        headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow"},
    )


@router.get("/terms", include_in_schema=False)
async def terms_page() -> HTMLResponse:
    return _legal_page("Пользовательское соглашение", TERMS_BODY)


@router.get("/privacy", include_in_schema=False)
async def privacy_page() -> HTMLResponse:
    return _legal_page("Политика конфиденциальности", PRIVACY_BODY)
