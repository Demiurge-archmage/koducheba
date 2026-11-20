"""Запросы данных для представлений: видимый контент и статистика."""

from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from .models import Module, StudyGroup, Task, UserProgress


def visible_modules_for_user(user):
    """Modules a user may open; unassigned teacher content is private by default."""
    queryset = Module.objects.all()
    if user.is_superuser:
        return queryset
    if user.is_teacher or user.is_teacher_coordinator:
        return queryset.filter(created_by=user)
    groups = StudyGroup.objects.filter(students=user)
    return queryset.filter(Q(groups__in=groups) | Q(tasks__groups__in=groups)).distinct()


def visible_tasks_for_user(user):
    """Task-level assignments override module-level assignments for that task."""
    queryset = Task.objects.select_related("module", "module__created_by")
    if user.is_superuser:
        return queryset
    if user.is_teacher or user.is_teacher_coordinator:
        return queryset.filter(module__created_by=user)
    groups = StudyGroup.objects.filter(students=user)
    return queryset.filter(Q(groups__in=groups) | (Q(groups__isnull=True) & Q(module__groups__in=groups))).distinct()


def student_stats(user):
    """Статистика ученика: стрик активных дней, задач за 12 недель, всего решено."""
    solved_dates = set(
        UserProgress.objects.filter(user=user, completed=True, completed_at__isnull=False).values_list(
            "completed_at__date", flat=True
        )
    )
    today = timezone.localdate()
    streak = 0
    day = today if today in solved_dates else today - timedelta(days=1)
    while day in solved_dates:
        streak += 1
        day -= timedelta(days=1)
    week_counts = [0] * 12
    for solved_date in solved_dates:
        days_ago = (today - solved_date).days
        if 0 <= days_ago < 84:
            week_counts[11 - days_ago // 7] += 1
    solved_total = UserProgress.objects.filter(user=user, completed=True).count()
    return {
        "streak": streak,
        "week_counts": week_counts,
        "solved_total": solved_total,
        "max_week": max(week_counts) or 1,
    }
