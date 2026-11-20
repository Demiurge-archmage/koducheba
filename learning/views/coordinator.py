"""Внутренняя панель управления пользователями для координатора и суперпользователя."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.core.validators import validate_email
from django.db.models import Q
from django.shortcuts import redirect, render

from ..models import User

PAGE_SIZE = 25

ROLE_FILTERS = {
    "student": Q(is_superuser=False, is_teacher=False, is_teacher_coordinator=False),
    "teacher": Q(is_teacher=True, is_teacher_coordinator=False, is_superuser=False),
    "coordinator": Q(is_teacher_coordinator=True, is_superuser=False),
    "admin": Q(is_superuser=True),
}


def _coordinator_page(request):
    """Контекст страницы панели: поиск, фильтр роли и постраничный список."""
    query = request.GET.get("q", "").strip()
    role = request.GET.get("role", "").strip()
    users = User.objects.all().order_by("username")
    if query:
        users = users.filter(Q(username__icontains=query) | Q(full_name__icontains=query))
    if role in ROLE_FILTERS:
        users = users.filter(ROLE_FILTERS[role])
    page_obj = Paginator(users, PAGE_SIZE).get_page(request.GET.get("page"))
    return {
        "managed_users": page_obj,
        "query": query,
        "role": role,
        "total_matching_users": users.count(),
    }


@login_required
def coordinator_panel(request):
    if not (request.user.is_superuser or request.user.is_teacher_coordinator):
        messages.error(request, "Эта страница доступна только координатору или администратору сайта.")
        return redirect("dashboard")

    posted = None  # значения из формы, чтобы вернуть их при ошибке валидации
    if request.method == "POST":
        action = request.POST.get("action", "")
        try:
            target = User.objects.get(pk=int(request.POST.get("user_id", "")))
        except (ValueError, TypeError, User.DoesNotExist):
            messages.error(request, "Пользователь не найден.")
            return redirect("coordinator_panel")

        # Координатор не может менять привилегированные аккаунты, себя или другого координатора.
        protected = target.is_superuser or target.is_teacher_coordinator or target.pk == request.user.pk
        if protected and not request.user.is_superuser:
            messages.error(request, "У этого аккаунта защищённые права; координатор не может его изменять.")
            return redirect("coordinator_panel")
        if target.is_superuser and target.pk == request.user.pk:
            messages.error(request, "Нельзя изменять собственную учётную запись администратора здесь.")
            return redirect("coordinator_panel")

        if action == "update_name":
            full_name = request.POST.get("full_name", "").strip()
            username = request.POST.get("username", "").strip()
            error = None
            if not full_name or len(full_name) > 100 or not username or len(username) > 150:
                error = "Имя и логин обязательны; проверьте длину значений."
            else:
                try:
                    validate_email(username)
                except ValidationError:
                    error = "Логином должна быть корректная электронная почта."
                else:
                    username = username.lower()
                    if (
                        User.objects.exclude(pk=target.pk)
                        .filter(Q(username__iexact=username) | Q(email__iexact=username))
                        .exists()
                    ):
                        error = "Аккаунт с такой электронной почтой уже существует."
            if error:
                messages.error(request, error)
                posted = {"user_id": target.pk, "full_name": full_name, "username": username}
            else:
                target.full_name = full_name
                target.username = username
                target.email = username
                target.save(update_fields=["full_name", "username", "email"])
                messages.success(request, f"Данные пользователя {username} обновлены.")
                return redirect("coordinator_panel")
        elif action == "toggle_teacher":
            if target.is_superuser or target.is_teacher_coordinator:
                messages.error(request, "Нельзя менять роль защищённого аккаунта этой кнопкой.")
            else:
                target.is_teacher = not target.is_teacher
                target.save(update_fields=["is_teacher"])
                if target.is_teacher:
                    messages.success(request, f"Пользователь {target.username} назначен преподавателем.")
                else:
                    messages.success(
                        request,
                        f"У пользователя {target.username} сняты права преподавателя. Его материалы и группы не удалены.",
                    )
            return redirect("coordinator_panel")
        else:
            messages.error(request, "Неизвестное действие.")
            return redirect("coordinator_panel")

    context = _coordinator_page(request)
    context["posted"] = posted
    return render(request, "coordinator_panel.html", context)
