"""Контекстные процессоры проекта."""

from . import theme


def theme(request):
    """Добавляет в каждый шаблон данные о выбранном оформлении страницы."""
    return theme.theme_context(request)
