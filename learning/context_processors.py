"""Контекстные процессоры проекта.

Важно: имя функции-процессора не должно совпадать с именем импортируемого
модуля (``theme``), иначе внутри функции ``theme`` имя ``theme`` будет указывать
на саму функцию и вызов ``theme.theme_context(...)`` упадёт с
``AttributeError: 'function' object has no attribute 'theme_context'``.
Модуль импортируется под псевдонимом ``theme_lib``.
"""

from django.utils.functional import cached_property

from . import theme as theme_lib


def ui_theme(request):
    """Добавляет в каждый шаблон данные о выбранном оформлении страницы."""
    return theme_lib.theme_context(request)


class _LazyUnreadCount:
    """Ленивое количество непрочитанных уведомлений.

    Обёртка нужна, чтобы запрос к базе выполнялся один раз на страницу и только
    если шаблон действительно обратился к значению (в контекст передаётся объект,
    а не результат запроса).
    """

    def __init__(self, request):
        self._request = request

    @cached_property
    def _value(self):
        from .models import SiteNotification

        return SiteNotification.objects.filter(
            recipient=self._request.user, is_read=False
        ).count()

    def __int__(self):
        return int(self._value)

    def __bool__(self):
        return bool(self._value)

    def __str__(self):
        return str(self._value)

    def __repr__(self):
        return repr(self._value)

    def __eq__(self, other):
        return self._value == other

    def __hash__(self):
        return hash(self._value)


def notifications_unread(request):
    """Число непрочитанных уведомлений пользователя, доступное всем шаблонам."""
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {"unread_count": 0}
    return {"unread_count": _LazyUnreadCount(request)}
