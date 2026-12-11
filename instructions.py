"""Пошаговые инструкции по подключению (единый источник для бота, сайта и мини-аппа).

Подключение — по ссылке подписки (https://sub.<домен>/s/{token}):
клиент импортирует подписку и сам выбирает лучший сервер (urltest).

Приложения:
- Android: K.O. Gateway (APK, RawlineCore) + AIVPN — config.app_android_url()
- iOS: Happ из App Store (основной), OpenFlux через TestFlight (резерв при белых
  списках) и K.O. Gateway для iOS (собственный WDTT-движок)
- Windows: PWDTT (qWDTT) — ссылка из админ-панели (config.APP_WINDOWS_URL)

Фото шагов лежат в app/web/static/instr/ и отдаются как /static/instr/<имя> —
один и тот же URL работает и на сайте, и в мини-аппе.
Шаг может быть без фото (img=None) — тогда рисуется просто текст.
"""
import config

PLATFORMS = {
    "android": {
        "title": "🤖 Android",
        "intro": (
            "Для Android — наше приложение <b>K.O. Gateway</b> (RawlineCore). "
            "Оно принимает ссылку подписки, само обновляет конфиг и держит "
            "резервные каналы WDTT Plus, OpenFlux, XHTTP и AIVPN.\n\n"
            "1. Скачайте K.O. Gateway (APK) по кнопке ниже.\n"
            "2. Нажмите «⚡ Подключить в 1 клик» — подписка импортируется сама.\n"
            "3. Включите туннель.\n\n"
            "🛡 Резерв <b>AIVPN</b> (маскировка под голосовые звонки) включается "
            "в приложении: «Резервные каналы» → AIVPN. Ключ выдаётся автоматически "
            "на ноде с AIVPN.\n\n"
            "⚠️ WDTT-канал работает через ваш VK-аккаунт: VK закрыл анонимный вход, "
            "поэтому в резервных каналах привяжите аккаунт VK (кнопка «Аккаунт VK» → "
            "войти) — иначе WDTT-канал напишет про запрет анонимного звонка."
        ),
        "app_url": config.app_android_url(),
        "app_label": "Скачать K.O. Gateway (APK)",
        "alt_apps": [],
        "steps": [
            (None, "Скачайте и установите K.O. Gateway (APK) по кнопке выше. Разрешите установку из этого источника."),
            (None, "Откройте профиль («👤 Моя подписка») и нажмите «⚡ Подключить в 1 клик» — приложение импортирует подписку по ссылке."),
            (None, "Включите переключатель туннеля и разрешите VPN-подключение Android."),
            (None, "Если оператор режет трафик, откройте «Резервные каналы» → AIVPN: канал маскируется под звонки и выживает в белых списках."),
            (None, "Для WDTT-канала привяжите аккаунт VK: «Резервные каналы» → WDTT Plus → «Аккаунт VK» → войти своим VK. Анонимный вход VK закрыл, без привязки WDTT не поднимется."),
        ],
    },
    "ios": {
        "title": "🍎 iOS / iPadOS",
        "intro": (
            "На iOS три рабочих пути — выберите по ситуации.\n\n"
            "<b>1. Happ (основной, App Store)</b> — импортирует подписку в один клик, "
            "работает у большинства операторов.\n"
            "<b>2. OpenFlux (TestFlight)</b> — резерв при жёстких белых списках: "
            "свой канал без российского сервера, ключ openflux:// выдаётся в профиле.\n"
            "<b>3. WDTT в K.O. Gateway для iOS</b> — собственный протокол поверх VK TURN. "
            "Happ и OpenFlux его не понимают: WDTT-канал включает только приложение "
            "K.O. Gateway для iOS, подписка приносит ключ wdtt:// автоматически. "
            "При первом включении войдите в VK в приложении: анонимный вход VK закрыл."
        ),
        "links": [
            ("https://apps.apple.com/us/app/happ-proxy-utility/id6504287215", "Happ (App Store)"),
            (config.APP_IOS_TESTFLIGHT_URL, "TestFlight (App Store)"),
            (config.APP_IOS_JOIN_URL, "OpenFlux (приглашение TestFlight)"),
        ]
        + (
            [(config.APP_IOS_KOGATEWAY_URL, "K.O. Gateway для iOS (WDTT)")]
            if (config.APP_IOS_KOGATEWAY_URL or "").strip()
            else []
        ),
        "steps": [
            (None, "Основной путь: установите Happ из App Store по кнопке выше."),
            (None, "Откройте страницу подключения («⚡ Подключить в 1 клик») и нажмите «⚡ Добавить в Happ»."),
            (None, "В Happ включите переключатель VPN → разрешите добавление конфигурации → статус «Подключено»."),
            (None, "Если оператор режет всё, кроме белых списков: установите TestFlight, примите приглашение OpenFlux, скопируйте ключ openflux:// из профиля и вставьте его в OpenFlux."),
            (None, "Нужен именно WDTT: установите K.O. Gateway для iOS, добавьте ссылку подписки — приложение поднимет WDTT-движок и поставит канал первым в auto-select."),
        ],
    },
    "windows": {
        "title": "🪟 Windows",
        "intro": (
            "Для Windows используем <b>PWDTT</b> (десктопный клиент WDTT).\n\n"
            "1. Скачайте PWDTT по кнопке ниже.\n"
            "2. Скопируйте wdtt:// ссылку из профиля.\n"
            "3. В PWDTT: вставьте ссылку → Подключиться.\n\n"
            "⚠️ VK закрыл анонимный вход: если клиент пишет про запрет анонимного "
            "звонка — нажмите кнопку <b>VK</b> в левом меню и войдите в свой аккаунт "
            "(плашка режима станет «Режим: cookies»)."
        ),
        "app_url": config.APP_WINDOWS_URL,
        "app_label": "Скачать PWDTT (Windows)",
        "alt_apps": [],
        "steps": [
            (None, "Скачайте PWDTT по кнопке выше и запустите."),
            (None, "Скопируйте wdtt:// ссылку из профиля (кнопка «👤 Моя подписка» в боте или на сайте)."),
            (None, "В PWDTT вставьте ссылку в поле ввода (Ctrl+V) → «Добавить» → конфигурация появится в списке."),
            (None, "Если при подключении VK отвечает «запрет анонимного звонка» — анонимный вход VK больше не работает: нажмите кнопку VK в левом меню и войдите в свой VK-аккаунт."),
            (None, "Убедитесь, что плашка режима показывает «Режим: cookies» (не «гость»), и нажмите «Подключиться» — трафик пойдёт через WDTT."),
        ],
    },
}

INTRO = (
    "🔐 <b>Подключение</b>\n\n"
    "Подключение по ссылке подписки — клиент сам выберет лучший сервер (urltest).\n\n"
    "Выберите вашу платформу:"
)

# Версия без HTML-тегов: подзаголовок страницы/шапки экранируется на сайте и
# в мини-аппе, поэтому с тегами там появлялись литералы «<b>».
INTRO_PLAIN = (
    "🔐 Подключение\n\n"
    "Подключение по ссылке подписки — клиент сам выберет лучший сервер (urltest).\n\n"
    "Выберите вашу платформу:"
)


def _ios_links() -> list[tuple[str, str]]:
    """Ссылки iOS на момент запроса — админка/окружение могут меняться."""
    links = [
        ("https://apps.apple.com/us/app/happ-proxy-utility/id6504287215", "Happ (App Store)"),
        (config.APP_IOS_TESTFLIGHT_URL, "TestFlight (App Store)"),
        (config.APP_IOS_JOIN_URL, "OpenFlux (приглашение TestFlight)"),
    ]
    ios_own = (getattr(config, "APP_IOS_KOGATEWAY_URL", "") or "").strip()
    if ios_own:
        links.append((ios_own, "K.O. Gateway для iOS (WDTT)"))
    return links


def platforms_with_windows_app(url: str) -> dict:
    """Копия PLATFORMS с подменённой ссылкой на приложение Windows."""
    import copy
    plats = copy.deepcopy(PLATFORMS)
    plats["windows"]["app_url"] = url
    # Android APK и iOS-ссылки пересобираются из актуального конфига.
    plats["android"]["app_url"] = config.app_android_url()
    plats["ios"]["links"] = _ios_links()
    return plats


def step_img(name: str) -> str:
    """URL картинки шага (статика сайта/приложения)."""
    return f"/static/instr/{name}"
