"""Назначения группам: дедлайны и уведомления о новых материалах."""

from datetime import datetime

from django.contrib import messages
from django.db.models import Q
from django.utils import timezone

from ..emails import queue_user_email
from ..models import AssignmentDeadline, SiteNotification, Task


def group_tasks(group):
    """Задачи, доступные группе: назначенные напрямую или через назначенный модуль."""
    return (
        Task.objects.filter(Q(groups=group) | (Q(groups__isnull=True) & Q(module__groups=group)))
        .distinct()
        .select_related("module")
        .order_by("module__order", "order", "id")
    )


def group_deadline_maps(group):
    """Дедлайны назначений группы: ({module_id: deadline}, {task_id: deadline})."""
    module_deadlines = {}
    task_deadlines = {}
    for item in AssignmentDeadline.objects.filter(group=group):
        if item.module_id:
            module_deadlines[item.module_id] = item
        elif item.task_id:
            task_deadlines[item.task_id] = item
    return module_deadlines, task_deadlines


def save_assignment_deadlines(request, group, kind, assigned_ids, raw_deadlines):
    """Сохраняет дедлайны вида '<kind>_<id>' -> 'ДД.ММ.ГГГГ [ЧЧ:ММ]' для назначенных элементов."""
    for pk in assigned_ids:
        field = f"{kind}_{pk}"
        raw = (raw_deadlines.get(field) or "").strip()
        lookup = {"group": group, f"{kind}_id": pk}
        if not raw:
            AssignmentDeadline.objects.filter(**lookup).delete()
            continue
        for fmt in ("%d.%m.%Y %H:%M", "%d.%m.%Y"):
            try:
                parsed = datetime.strptime(raw, fmt)
            except ValueError:
                continue
            deadline = timezone.make_aware(parsed, timezone.get_current_timezone())
            if deadline <= timezone.now():
                messages.warning(
                    request, "Дедлайн должен быть в будущем — значение для одного из назначений не сохранено."
                )
                break
            AssignmentDeadline.objects.update_or_create(
                defaults={"deadline": deadline, "reminder_sent": False}, **lookup
            )
            break
        else:
            messages.warning(request, f"Дедлайн «{raw}» не распознан — используйте формат ДД.ММ.ГГГГ ЧЧ:ММ.")


def notify_new_assignments(group, assigned_modules, assigned_tasks, actor):
    """Письмо и уведомление на сайте ученикам группы о новых назначениях."""
    targets = []
    for module in assigned_modules:
        targets.append(("модуль", module.title, module))
    for task in assigned_tasks:
        targets.append(("задача", task.title, task))
    if not targets:
        return
    students = list(group.students.filter(is_active=True))
    subject = f"Новые материалы в группе «{group.name}»"
    SiteNotification.objects.bulk_create(
        [
            SiteNotification(
                recipient=student,
                actor=actor,
                group=group,
                task=obj if isinstance(obj, Task) else None,
                notification_type=SiteNotification.TYPE_ASSIGNMENT,
                message=f"Преподаватель {actor.full_name or actor.username} назначил {kind} «{title}» в группе «{group.name}».",
            )
            for kind, title, obj in targets
            for student in students
        ]
    )
    listing = "\n".join(f"- {kind} «{title}»" for kind, title, _ in targets)
    body = (
        f"Здравствуйте!\n\nПреподаватель {actor.full_name or actor.username} назначил новые материалы "
        f"группе «{group.name}»:\n{listing}\n\nОткройте сайт, чтобы приступить к работе."
    )
    for student in students:
        queue_user_email(student, subject, body)
