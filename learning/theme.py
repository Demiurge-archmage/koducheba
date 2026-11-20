"""Настройки пользовательского оформления (светлая/тёмная тема).

Режим хранится в cookie, поэтому сервер может сразу отрисовать нужную тему и не
полагаться только на JavaScript. Доступно два режима: светлый и тёмный; режим
«авто» (следовать системной теме браузера) убран, по умолчанию — светлая тема.
Значения принимаются только из белого списка — произвольные строки пользователя
в разметку не попадают.
"""

from django.utils.safestring import mark_safe

COOKIE_NAME = "ui_theme"
USER_FIELD = "theme_mode"
MAX_AGE = 60 * 60 * 24 * 365  # год, как у остальных несессионных настроек интерфейса

LIGHT = "light"
DARK = "dark"
MODES = (LIGHT, DARK)
DEFAULT_MODE = LIGHT
NEXT_MODE = {LIGHT: DARK, DARK: LIGHT}
LABELS = {LIGHT: "Светлое", DARK: "Тёмное"}
ICONS = {LIGHT: "☀️", DARK: "🌙"}

# Скрипт в <head>: применяет сохранённый режим до первой отрисовки страницы,
# чтобы при тёмной теме не было «вспышки» светлого оформления.
BOOTSTRAP_SCRIPT = mark_safe(
    "<script>(function(){"
    "var d=document.documentElement;"
    'function c(n){var m=("; "+d.cookie).match(new RegExp("; "+n+"=([^;]*)"));'
    "return m?decodeURIComponent(m[1]):null;}"
    "var s=null;try{s=localStorage.getItem('theme');}catch(e){}"
    "var v=['light','dark'];"
    # Сохранённый ранее режим 'auto' больше не поддерживается — считаем его светлой темой.
    "if(s==='auto'){s='light';try{localStorage.setItem('theme',s);}catch(e){}}"
    "var cv=c('%(cookie)s');if(cv==='auto'){cv='light';}"
    "var mode=v.indexOf(s)>-1?s:(v.indexOf(cv)>-1?cv:'light');"
    "d.dataset.themeMode=mode;"
    "d.dataset.theme=mode==='dark'?'dark':'light';"
    "})();</script>".replace("%(cookie)s", COOKIE_NAME)
)


def normalize_mode(value):
    """Возвращает режим из белого списка либо пустую строку."""
    value = (value or "").strip().lower()
    return value if value in MODES else ""


def resolve_mode(request):
    """Определяет режим оформления для запроса.

    Приоритет: значение из POST (только что нажатый переключатель), затем
    сохранённая настройка пользователя, затем cookie гостя, по умолчанию
    светлая тема. Устаревшее значение «auto» трактуется как светлая тема.
    """
    raw = ""
    if request.method == "POST":
        raw = request.POST.get("mode") or ""

    user = getattr(request, "user", None)
    if not raw and user is not None and user.is_authenticated:
        raw = getattr(user, USER_FIELD, "") or ""

    if not raw:
        raw = request.COOKIES.get(COOKIE_NAME) or ""

    if raw.strip().lower() == "auto":
        return LIGHT
    return normalize_mode(raw) or DEFAULT_MODE


def resolved_theme(mode):
    """Значение data-theme, которое можно отрисовать на сервере."""
    return "dark" if mode == DARK else "light"


def theme_context(request, mode=None):
    """Словарь для шаблона base.html с данными о текущей теме."""
    mode = mode or resolve_mode(request)
    return {
        "theme_mode": mode,
        "theme_resolved": resolved_theme(mode),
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
