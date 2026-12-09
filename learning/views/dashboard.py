"""Панель управления, просмотр модуля и лента уведомлений."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Count, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render

from ..models import (
    AssignmentDeadline,
    Module,
    SiteNotification,
    StudyGroup,
    UserProgress,
)
from ..selectors import student_stats, visible_modules_for_user, visible_tasks_for_user


@login_required
def dashboard(request):
    if request.user.is_superuser:
        modules = (
            Module.objects.all()
            .select_related("created_by")
            .annotate(total_tasks=Count("tasks", distinct=True))
            .order_by("order", "id")
        )
        completed_by_module = dict(
            UserProgress.objects.filter(user=request.user, completed=True)
            .exclude(task__test_cases=[])
            .values("task__module_id")
            .annotate(done=Count("id"))
            .values_list("task__module_id", "done")
        )
        for module in modules:
            completed = completed_by_module.get(module.pk, 0)
            module.progress = {
                "completed": completed,
                "total": module.total_tasks,
                "percent": completed / module.total_tasks * 100 if module.total_tasks else 0,
            }
        return render(request, "dashboard.html", {"modules": modules, "is_student_view": False})

    if request.user.is_teacher or request.user.is_teacher_coordinator:
        modules = (
            Module.objects.filter(created_by=request.user)
            .select_related("created_by")
            .annotate(
                total_tasks=Count("tasks", distinct=True),
                completed_tasks=Count(
                    "tasks",
                    filter=Q(tasks__user_progress__user=request.user, tasks__user_progress__completed=True)
                    & ~Q(tasks__test_cases=[]),
                    distinct=True,
                ),
            )
            .order_by("order", "id")
        )
        for module in modules:
            module.progress = {
                "completed": module.completed_tasks,
                "total": module.total_tasks,
                "percent": module.completed_tasks / module.total_tasks * 100 if module.total_tasks else 0,
            }
        return render(request, "dashboard.html", {"modules": modules, "is_student_view": False})

    groups = StudyGroup.objects.filter(students=request.user).select_related("teacher").order_by("name", "id")
    group_sections = []
    all_module_ids = set()
    for group in groups:
        task_filter = Q(tasks__groups=group) | (Q(tasks__groups__isnull=True) & Q(groups=group))
        group_modules = (
            Module.objects.filter(Q(groups=group) | Q(tasks__groups=group))
            .distinct()
            .select_related("created_by")
            .annotate(
                total_tasks=Count("tasks", filter=task_filter, distinct=True),
                completed_tasks=Count(
                    "tasks",
                    filter=(
                        task_filter
                        & Q(tasks__user_progress__user=request.user, tasks__user_progress__completed=True)
                        & ~Q(tasks__test_cases=[])
                    ),
                    distinct=True,
                ),
            )
            .order_by("order", "id")
        )
        for module in group_modules:
            module.progress = {
                "completed": module.completed_tasks,
                "total": module.total_tasks,
                "percent": module.completed_tasks / module.total_tasks * 100 if module.total_tasks else 0,
            }
            all_module_ids.add(module.pk)
        group_sections.append({"group": group, "modules": group_modules})

    return render(
        request,
        "dashboard.html",
        {
            "modules": Module.objects.filter(pk__in=all_module_ids),
            "group_sections": group_sections,
            "is_student_view": True,
            "stats": student_stats(request.user),
        },
    )


# Просмотр модуля
@login_required
def view_module(request, module_id):
    module = get_object_or_404(visible_modules_for_user(request.user), pk=module_id)
    tasks = visible_tasks_for_user(request.user).filter(module=module)

    completed_task_ids = list(
        UserProgress.objects.filter(
            user=request.user,
            completed=True,
            task__in=tasks,
        )
        .exclude(task__test_cases=[])
        .values_list("task_id", flat=True)
    )
    total_tasks = tasks.count()
    completed_count = len(completed_task_ids)
    progress_percent = round(completed_count / total_tasks * 100) if total_tasks else 0

    assignment_deadlines = {}
    if not (request.user.is_teacher or request.user.is_teacher_coordinator or request.user.is_superuser):
        group_ids = StudyGroup.objects.filter(students=request.user).values_list("pk", flat=True)
        for item in (
            AssignmentDeadline.objects.filter(group_id__in=group_ids)
            .filter(Q(module=module) | Q(task__module=module))
            .select_related("group")
        ):
            assignment_deadlines[item.task_id or "module"] = item

    return render(
        request,
        "module_view.html",
        {
            "module": module,
            "tasks": tasks,
            "completed_task_ids": completed_task_ids,
            "assignment_deadlines": assignment_deadlines,
            "progress": {
                "completed": completed_count,
                "total": total_tasks,
                "percent": progress_percent,
            },
        },
    )


@login_required
def notifications_unread_count(request):
    """JSON: число непрочитанных уведомлений. Опрашивается JS на всех
    страницах, чтобы обновлять бейдж у кнопки профиля без перезагрузки."""
    count = SiteNotification.objects.filter(recipient=request.user, is_read=False).count()
    return JsonResponse({"unread": count})


@login_required
def notifications(request):
    notification_list = SiteNotification.objects.filter(recipient=request.user).select_related(
        "actor", "group", "invitation"
    )
    if request.method == "POST" and request.POST.get("action") == "mark_all_read":
        notification_list.filter(is_read=False).update(is_read=True)
        messages.success(request, "Уведомления отмечены как прочитанные.")
        return redirect("notifications")
    # Уведомления считаются просмотренными сразу при открытии страницы;
    # идентификаторы только что прочитанных передаются в шаблон, чтобы пометить их «Новое».
    fresh_ids = set(notification_list.filter(is_read=False).values_list("pk", flat=True))
    if fresh_ids:
        SiteNotification.objects.filter(recipient=request.user, pk__in=fresh_ids).update(is_read=True)
    return render(request, "notifications.html", {"notifications": notification_list, "fresh_ids": fresh_ids})
