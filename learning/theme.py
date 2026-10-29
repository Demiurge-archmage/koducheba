"""Настройки пользовательского оформления (светлая/тёмная тема).

Режим хранится в cookie, поэтому сервер может сразу отрисовать нужную тему и не
полагаться только на JavaScript. Доступно три режима: светлый, тёмный и «авто»
(следовать системной теме браузера). Значения принимаются только из белого
списка — произвольные строки пользователя в разметку не попадают.
"""

from django.utils.safestring import mark_safe

COOKIE_NAME = "ui_theme"
USER_FIELD = "theme_mode"
MAX_AGE = 60 * 60 * 24 * 365  # год, как у остальных несессионных настроек интерфейса

LIGHT = "light"
DARK = "dark"
AUTO = "auto"
MODES = (LIGHT, DARK, AUTO)
NEXT_MODE = {LIGHT: DARK, DARK: AUTO, AUTO: LIGHT}
LABELS = {LIGHT: "Светлое", DARK: "Тёмное", AUTO: "Авто"}
ICONS = {LIGHT: "☀️", DARK: "🌙", AUTO: "🌗"}

# Скрипт в <head>: применяет сохранённый режим до первой отрисовки страницы,
# чтобы при тёмной теме не было «вспышки» светлого оформления.
BOOTSTRAP_SCRIPT = mark_safe(
    "<script>(function(){"
    "var d=document.documentElement;"
    "function c(n){var m=(\"; \"+d.cookie).match(new RegExp(\"; \"+n+\"=([^;]*)\"));"
    "return m?decodeURIComponent(m[1]):null;}"
    "var s=null;try{s=localStorage.getItem('theme');}catch(e){}"
    "var v=['light','dark','auto'];"
    "var mode=v.indexOf(s)>-1?s:(v.indexOf(c('%(cookie)s'))>-1?c('%(cookie)s'):'auto');"
    "var mq=window.matchMedia?window.matchMedia('(prefers-color-scheme: dark)'):null;"
    "d.dataset.themeMode=mode;"
    "d.dataset.theme=mode==='dark'||(mode==='auto'&&mq&&mq.matches)?'dark':'light';"
    "})();</script>" % {"cookie": COOKIE_NAME}
)


def normalize_mode(value):
    """Возвращает режим из белого списка либо пустую строку."""
    value = (value or "").strip().lower()
    return value if value in MODES else ""


def resolve_mode(request):
    """Определяет режим оформления для запроса.

    Приоритет: значение из POST (только что нажатый переключатель), затем
    сохранённая настройка пользователя, затем cookie гостя, по умолчанию «авто».
    """
    if request.method == "POST":
        mode = normalize_mode(request.POST.get("mode"))
        if mode:
            return mode

    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated:
        mode = normalize_mode(getattr(user, USER_FIELD, ""))
        if mode:
            return mode

    return normalize_mode(request.COOKIES.get(COOKIE_NAME)) or AUTO


def client_prefers_dark(request):
    """Системная тема клиента, если браузер прислал её в клиентном заголовке."""
    return request.headers.get("Sec-CH-Prefers-Color-Scheme", "").strip().lower() == "dark"


def resolved_theme(mode, prefers_dark=False):
    """Значение data-theme, которое можно отрисовать на сервере.

    В режиме «авто» используется подсказка из Sec-CH-Prefers-Color-Scheme; если
    её нет, остаётся светлая тема, а JavaScript уточнит выбор до отрисовки.
    """
    if mode == DARK:
        return "dark"
    if mode == LIGHT:
        return "light"
    return "dark" if prefers_dark else "light"


def theme_context(request, mode=None):
    """Словарь для шаблона base.html с данными о текущей теме."""
    mode = mode or resolve_mode(request)
    return {
        "theme_mode": mode,
        "theme_resolved": resolved_theme(mode, client_prefers_dark(request)),
        "theme_next_mode": NEXT_MODE[mode],
        "theme_mode_label": LABELS[mode],
        "theme_icon": ICONS[mode],
        "theme_bootstrap_script": BOOTSTRAP_SCRIPT,
    }


def set_theme_cookie(response, mode, request=None):
    """Записывает выбранный режим в cookie ответа (только разрешённые значения)."""
    mode = normalize_mode(mode)
    if not mode:
        return response
    if request is not None:
        response.request = request
    response.set_cookie(
        COOKIE_NAME,
        mode,
        max_age=MAX_AGE,
        httponly=False,  # нужен JS-переключателю до обращения к серверу
        samesite="Lax",
        secure=getattr(getattr(response, "request", None), "is_secure", lambda: False)(),
    )
    return response
