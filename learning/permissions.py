"""Проверка ролей и владения объектами.

Проверка выполняется на сервере, независимо от того, какие кнопки
отображены в HTML.
"""

from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect

from .models import Module, Task


def teacher_required(request):
    if not (request.user.is_teacher or request.user.is_teacher_coordinator or request.user.is_superuser):
        messages.error(request, "Доступ только для преподавателей")
        return redirect("dashboard")
    return None


def owned_module_or_404(request, module_id):
    """Возвращает модуль только его создателю (или администратору)."""
    queryset = Module.objects.all()
    if not request.user.is_superuser:
        queryset = queryset.filter(created_by=request.user)
    return get_object_or_404(queryset, pk=module_id)


def owned_task_or_404(request, task_id):
    """Задачей может управлять создатель родительского модуля."""
    queryset = Task.objects.select_related("module", "module__created_by")
    if not request.user.is_superuser:
        queryset = queryset.filter(module__created_by=request.user)
    return get_object_or_404(queryset, pk=task_id)
