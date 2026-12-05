"""Пошаговые инструкции по подключению (единый источник для бота, сайта и мини-аппа).

Подключение — по ссылке подписки (https://sub.<домен>/s/{token}):
клиент импортирует подписку и сам выбирает лучший сервер (urltest).

Приложения:
- Android: Rawline (APK) — ссылка из config.APP_ANDROID_URL
- iOS: Happ из App Store; резерв — OpenFlux через TestFlight (config.APP_IOS_JOIN_URL)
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
            "Для Android используем приложение <b>Rawline</b> — "
            "подключение по ссылке подписки, работает у всех операторов.\n\n"
            "1. Скачайте Rawline (APK) по кнопке ниже.\n"
            "2. Откройте ссылку подписки из профиля или нажмите «⚡ Подключить в 1 клик».\n"
            "3. В Rawline нажмите «Подключиться»."
        ),
        "app_url": config.APP_ANDROID_URL,
        "app_label": "Скачать Rawline (APK)",
        "alt_apps": [],
        "steps": [
            (None, "Установите Rawline (APK) из ссылки выше и откройте приложение."),
            (None, "Скопируйте ссылку подписки из профиля (кнопка «👤 Моя подписка» в боте или на сайте) или нажмите «⚡ Подключить в 1 клик»."),
            (None, "В Rawline: «+» → «Импорт по URL» — вставьте ссылку подписки."),
            (None, "Нажмите на профиль → «Подключиться» → статус «Подключено»."),
        ],
    },
    "ios": {
        "title": "🍎 iOS / iPadOS",
        "intro": (
            "Для iOS используем приложение <b>Happ</b> из App Store.\n\n"
            "1. Установите Happ по кнопке ниже.\n"
            "2. Нажмите «⚡ Добавить в Happ» на странице подключения — подписка добавится автоматически.\n"
            "3. Включите VPN.\n\n"
            "🛡 Резерв при жёстких белых списках: <b>OpenFlux через TestFlight</b> (кнопка ниже)."
        ),
        "links": [
            ("https://apps.apple.com/us/app/happ-proxy-utility/id6504287215", "Happ (App Store)"),
            (config.APP_IOS_TESTFLIGHT_URL, "TestFlight (App Store)"),
            (config.APP_IOS_JOIN_URL, "OpenFlux (приглашение TestFlight)"),
        ],
        "steps": [
            (None, "Установите Happ из App Store по кнопке выше."),
            (None, "Откройте страницу подключения («⚡ Подключить в 1 клик») и нажмите «⚡ Добавить в Happ»."),
            (None, "В Happ включите переключатель VPN → разрешите добавление конфигурации → статус «Подключено»."),
        ],
    },
    "windows": {
        "title": "🪟 Windows",
        "intro": (
            "Для Windows используем <b>PWDTT</b> (десктопный клиент WDTT).\n\n"
            "1. Скачайте PWDTT по кнопке ниже.\n"
            "2. Скопируйте wdtt:// ссылку из профиля.\n"
            "3. В PWDTT: вставьте ссылку → Подключиться."
        ),
        "app_url": config.APP_WINDOWS_URL,
        "app_label": "Скачать PWDTT (Windows)",
        "alt_apps": [],
        "steps": [
            (None, "Скачайте PWDTT по кнопке выше и запустите."),
            (None, "Скопируйте wdtt:// ссылку из профиля (кнопка «👤 Моя подписка» в боте или на сайте)."),
            (None, "В PWDTT вставьте ссылку в поле ввода (Ctrl+V) → «Добавить» → конфигурация появится в списке."),
            (None, "Нажмите «Подключиться» у профиля → трафик пойдёт через WDTT."),
        ],
    },
}

INTRO = (
    "🔐 <b>Подключение через WDTT</b>\n\n"
    "WDTT маскируется под звонки VK Calls и работает у всех операторов.\n\n"
    "Выберите вашу платформу:"
)

# Версия без HTML-тегов: подзаголовок страницы/шапки экранируется на сайте и
# в мини-аппе, поэтому с тегами там появлялись литералы «<b>».
INTRO_PLAIN = (
    "🔐 Подключение через WDTT\n\n"
    "WDTT маскируется под звонки VK Calls и работает у всех операторов.\n\n"
    "Выберите вашу платформу:"
)


def platforms_with_windows_app(url: str) -> dict:
    """Копия PLATFORMS с подменённой ссылкой на приложение Windows."""
    import copy
    plats = copy.deepcopy(PLATFORMS)
    plats["windows"]["app_url"] = url
    return plats


def step_img(name: str) -> str:
    """URL картинки шага (статика сайта/приложения)."""
    return f"/static/instr/{name}"
