"""Общие страницы: главная, обработчики ошибок, переключение темы."""

from django.shortcuts import redirect, render, reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST


# Главная страница
def index(request):
    if request.user.is_authenticated:
        return redirect("dashboard")
    return render(request, "index.html")


# Кастомные страницы ошибок (подключены через handler* в learning_project/urls.py).
# 500 не использует base.html: при серьёзном сбое (например, недоступна база)
# контекстные процессоры и шаблоны с запросами к БД могут не сработать повторно.
def error_400(request, exception):
    return render(request, "errors/400.html", status=400)


def error_403(request, exception):
    return render(request, "errors/403.html", status=403)


def error_404(request, exception):
    return render(request, "errors/404.html", status=404)


def error_500(request):
    return render(request, "errors/500.html", status=500)


# Оформление (светлая/тёмная тема)
@require_POST
def set_theme(request):
    """Переключает оформление интерфейса.

    Работает и для гостей (значение кладётся в cookie), и для залогиненных
    пользователей (настройка сохраняется в профиле). Принимается только значение
    из белого списка ``theme.MODES`` — произвольные строки игнорируются, поэтому
    данные пользователя не попадают в разметку и в cookie без проверки.
    """
    from .. import theme as theme_lib

    mode = theme_lib.normalize_mode(request.POST.get("mode"))
    if not mode:
        mode = theme_lib.DEFAULT_MODE

    if request.user.is_authenticated and request.user.theme_mode != mode:
        request.user.theme_mode = mode
        request.user.save(update_fields=["theme_mode"])

    redirect_to = request.POST.get("next") or request.META.get("HTTP_REFERER") or reverse("index")
    # Защита от open-redirect: принимаем только относительный путь с этого хоста.
    if not url_has_allowed_host_and_scheme(redirect_to, allowed_hosts=None, require_https=request.is_secure()):
        redirect_to = reverse("index")

    response = redirect(redirect_to)
    return theme_lib.set_theme_cookie(response, mode, request=request)
