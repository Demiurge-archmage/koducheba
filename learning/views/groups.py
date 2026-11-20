"""Группы преподавателя: состав, приглашения, назначения, успеваемость, комментарии."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Count
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from ..emails import queue_user_email
from ..models import (
    GroupInvitation,
    Module,
    SiteNotification,
    StudyGroup,
    Submission,
    Task,
    TaskComment,
    User,
    UserProgress,
)
from ..permissions import teacher_required
from ..services.assignments import (
    group_deadline_maps,
    group_tasks,
    notify_new_assignments,
    save_assignment_deadlines,
)
from ..services.students import search_students_for_group as find_students_for_group

MAX_GROUPS_PER_TEACHER = 50


@login_required
@require_POST
def respond_to_group_invitation(request, invitation_id):
    response_value = request.POST.get("response", "")
    if response_value not in ("accept", "reject"):
        messages.error(request, "Неизвестный ответ на приглашение.")
        return redirect("notifications")

    with transaction.atomic():
        invitation = get_object_or_404(
            GroupInvitation.objects.select_for_update(of=("self",)).select_related("group", "invited_by"),
            pk=invitation_id,
            student=request.user,
        )
        if invitation.status != GroupInvitation.STATUS_PENDING:
            messages.info(request, "На это приглашение уже был дан ответ.")
            return redirect("notifications")

        accepted = response_value == "accept"
        invitation.status = GroupInvitation.STATUS_ACCEPTED if accepted else GroupInvitation.STATUS_REJECTED
        invitation.responded_at = timezone.now()
        invitation.save(update_fields=["status", "responded_at"])
        if accepted:
            invitation.group.students.add(request.user)
            messages.success(request, f"Вы вступили в группу «{invitation.group.name}».")
        else:
            messages.info(request, f"Вы отклонили приглашение в группу «{invitation.group.name}».")

        SiteNotification.objects.filter(
            recipient=request.user,
            invitation=invitation,
            notification_type=SiteNotification.TYPE_GROUP_INVITATION,
        ).update(is_read=True)
        teacher = invitation.group.teacher
        if teacher:
            verb = "принял" if accepted else "отклонил"
            SiteNotification.objects.create(
                recipient=teacher,
                actor=request.user,
                group=invitation.group,
                invitation=invitation,
                notification_type=SiteNotification.TYPE_GROUP_INVITATION_RESPONSE,
                message=f"Ученик {request.user.full_name or request.user.username} {verb} приглашение в группу «{invitation.group.name}».",
            )
    return redirect("notifications")


# Группы преподавателя и управление составом.
@login_required
def study_groups(request):
    denied = teacher_required(request)
    if denied:
        return denied

    if request.method == "POST":
        name = request.POST.get("name", "").strip()
        description = request.POST.get("description", "").strip()
        if not name or len(name) > 120:
            messages.error(request, "Название группы обязательно и должно быть не длиннее 120 символов.")
        elif StudyGroup.objects.filter(teacher=request.user).count() >= MAX_GROUPS_PER_TEACHER:
            messages.error(
                request, f"Достигнут лимит: не больше {MAX_GROUPS_PER_TEACHER} групп у одного преподавателя."
            )
        else:
            group = StudyGroup.objects.create(
                name=name,
                description=description,
                teacher=request.user,
            )
            messages.success(request, f"Группа «{group.name}» создана.")
            return redirect("study_group_detail", group_id=group.id)

    groups = StudyGroup.objects.filter(teacher=request.user).annotate(student_count=Count("students", distinct=True))
    return render(request, "study_groups.html", {"study_groups": groups})


@login_required
def study_group_detail(request, group_id):
    denied = teacher_required(request)
    if denied:
        return denied

    group = get_object_or_404(
        StudyGroup.objects.prefetch_related("students", "modules", "tasks"),
        pk=group_id,
        teacher=request.user,
    )
    owned_modules = Module.objects.filter(created_by=request.user).prefetch_related("tasks")
    owned_tasks = Task.objects.filter(module__created_by=request.user).select_related("module")

    if request.method == "POST":
        assignment_type = request.POST.get("assignment_type", "")
        if assignment_type == "modules":
            raw_ids = request.POST.getlist("module_ids")
            try:
                ids = {int(value) for value in raw_ids}
            except (TypeError, ValueError):
                messages.error(request, "Некорректный список модулей.")
                return redirect("study_group_detail", group_id=group.pk)
            selected = owned_modules.filter(pk__in=ids)
            if selected.count() != len(ids):
                messages.error(request, "Можно назначать группе только свои модули.")
            else:
                previous_ids = set(group.modules.values_list("pk", flat=True))
                group.modules.set(selected)
                save_assignment_deadlines(request, group, "module", ids, request.POST.dict())
                messages.success(request, "Список модулей группы обновлён.")
                new_modules = [module for module in selected if module.pk not in previous_ids]
                if new_modules:
                    notify_new_assignments(group, new_modules, [], request.user)
            return redirect("study_group_detail", group_id=group.pk)
        if assignment_type == "tasks":
            raw_ids = request.POST.getlist("task_ids")
            try:
                ids = {int(value) for value in raw_ids}
            except (TypeError, ValueError):
                messages.error(request, "Некорректный список задач.")
                return redirect("study_group_detail", group_id=group.pk)
            selected = owned_tasks.filter(pk__in=ids)
            if selected.count() != len(ids):
                messages.error(request, "Можно назначать группе только свои задачи.")
            else:
                previous_ids = set(group.tasks.values_list("pk", flat=True))
                group.tasks.set(selected)
                save_assignment_deadlines(request, group, "task", ids, request.POST.dict())
                messages.success(request, "Список задач группы обновлён.")
                new_tasks = [task for task in selected if task.pk not in previous_ids]
                if new_tasks:
                    notify_new_assignments(group, [], new_tasks, request.user)
            return redirect("study_group_detail", group_id=group.pk)

    query = request.GET.get("q", "").strip()
    search_results = find_students_for_group(group, query) if query else []
    assigned_module_ids = set(group.modules.values_list("pk", flat=True))
    assigned_task_ids = set(group.tasks.values_list("pk", flat=True))
    module_deadlines, task_deadlines = group_deadline_maps(group)

    return render(
        request,
        "study_group_detail.html",
        {
            "study_group": group,
            "students": group.students.order_by("full_name", "username"),
            "pending_invitations": group.invitations.filter(status=GroupInvitation.STATUS_PENDING)
            .select_related("student")
            .order_by("-created_at"),
            "query": query,
            "search_results": search_results,
            "available_modules": owned_modules,
            "available_tasks": owned_tasks,
            "assigned_module_ids": assigned_module_ids,
            "assigned_task_ids": assigned_task_ids,
            "module_deadlines": module_deadlines,
            "task_deadlines": task_deadlines,
        },
    )


@login_required
def search_students_for_group(request, group_id):
    """JSON endpoint для динамического поиска учеников при вводе текста."""
    denied = teacher_required(request)
    if denied:
        return JsonResponse({"error": "Недостаточно прав."}, status=403)

    group = get_object_or_404(StudyGroup, pk=group_id, teacher=request.user)
    query = request.GET.get("q", "").strip()
    if not query:
        return JsonResponse({"results": []})

    results = find_students_for_group(group, query)
    return JsonResponse(
        {
            "results": [
                {
                    "id": student.pk,
                    "name": student.full_name or student.username,
                    "username": student.username,
                    "add_url": reverse("add_student_to_group", args=[group.pk]),
                }
                for student in results
            ]
        }
    )


@login_required
@require_POST
def add_student_to_group(request, group_id):
    denied = teacher_required(request)
    if denied:
        return denied

    wants_json = request.headers.get("X-Requested-With") == "XMLHttpRequest"
    group = get_object_or_404(StudyGroup, pk=group_id, teacher=request.user)
    user_id = request.POST.get("user_id", "").strip()
    try:
        student = User.objects.get(
            pk=int(user_id), is_teacher=False, is_teacher_coordinator=False, is_superuser=False, is_active=True
        )
    except (ValueError, TypeError, User.DoesNotExist):
        message = "Ученик не найден. Можно приглашать только активные ученические аккаунты."
        if wants_json:
            return JsonResponse({"ok": False, "message": message}, status=404)
        messages.error(request, message)
        return redirect("study_group_detail", group_id=group.id)

    if group.students.filter(pk=student.pk).exists():
        message = "Ученик уже состоит в этой группе."
        if wants_json:
            return JsonResponse({"ok": False, "message": message}, status=409)
        messages.info(request, message)
        return redirect("study_group_detail", group_id=group.id)

    invitation, created = GroupInvitation.objects.get_or_create(
        group=group,
        student=student,
        status=GroupInvitation.STATUS_PENDING,
        defaults={"invited_by": request.user},
    )
    if created:
        SiteNotification.objects.create(
            recipient=student,
            actor=request.user,
            group=group,
            invitation=invitation,
            notification_type=SiteNotification.TYPE_GROUP_INVITATION,
            message=f"Преподаватель {request.user.full_name or request.user.username} приглашает вас в группу «{group.name}».",
        )
        queue_user_email(
            student,
            f"Приглашение в группу «{group.name}»",
            f"Здравствуйте!\n\nПреподаватель {request.user.full_name or request.user.username} приглашает вас в группу «{group.name}».\n"
            f"Зайдите на сайт и откройте уведомления, чтобы принять или отклонить приглашение.",
        )
        message = f"Приглашение отправлено ученику {student.full_name or student.username}. Доступ появится только после принятия."
    else:
        message = "Приглашение этому ученику уже ожидает ответа."
    if wants_json:
        return JsonResponse(
            {
                "ok": True,
                "created": created,
                "message": message,
                "student_name": student.full_name or student.username,
                "invited_at": timezone.localtime(invitation.created_at).strftime("%d.%m.%Y %H:%M"),
            }
        )
    if created:
        messages.success(request, message)
    else:
        messages.info(request, message)
    return redirect("study_group_detail", group_id=group.id)


@login_required
@require_POST
def remove_student_from_group(request, group_id, user_id):
    denied = teacher_required(request)
    if denied:
        return denied

    group = get_object_or_404(StudyGroup, pk=group_id, teacher=request.user)
    student = get_object_or_404(group.students, pk=user_id, is_teacher=False)
    group.students.remove(student)
    messages.success(request, f"Ученик {student.full_name or student.username} удалён из группы «{group.name}».")
    return redirect("study_group_detail", group_id=group.id)


@login_required
@require_POST
def delete_study_group(request, group_id):
    denied = teacher_required(request)
    if denied:
        return denied

    group = get_object_or_404(StudyGroup, pk=group_id, teacher=request.user)
    name = group.name
    group.delete()
    messages.success(request, f"Группа «{name}» удалена.")
    return redirect("study_groups")


# Дашборд успеваемости: таблица «ученик × задача» с попытками и комментариями.
@login_required
def group_progress(request, group_id):
    denied = teacher_required(request)
    if denied:
        return denied
    group = get_object_or_404(
        StudyGroup.objects.prefetch_related("students"),
        pk=group_id,
        teacher=request.user,
    )
    tasks = list(group_tasks(group))
    students = list(group.students.order_by("full_name", "username"))
    task_ids = [task.pk for task in tasks]

    progress_rows = UserProgress.objects.filter(task_id__in=task_ids, user__in=students, completed=True)
    completed_map = {(row.user_id, row.task_id) for row in progress_rows}
    attempts_map = {
        (row["user_id"], row["task"]): row["attempts"]
        for row in Submission.objects.filter(task_id__in=task_ids, user__in=students)
        .values("user_id", "task")
        .annotate(attempts=Count("id"))
    }
    comments = {
        (comment.task_id, comment.student_id): comment
        for comment in TaskComment.objects.filter(task_id__in=task_ids, student__in=students).select_related("author")
    }

    matrix = []
    stuck_students = []
    for student in students:
        cells = []
        completed_count = 0
        attempts_total = 0
        for task in tasks:
            done = (student.pk, task.pk) in completed_map
            attempts = attempts_map.get((student.pk, task.pk), 0)
            cells.append(
                {
                    "task": task,
                    "done": done,
                    "attempts": attempts,
                    "comment": comments.get((task.pk, student.pk)),
                }
            )
            completed_count += 1 if done else 0
            attempts_total += attempts
        if tasks and completed_count == 0 and attempts_total > 0:
            stuck_students.append(student)
        matrix.append({"student": student, "cells": cells, "completed": completed_count, "attempts": attempts_total})

    task_stats = []
    for task in tasks:
        attempted = [attempts_map.get((student.pk, task.pk), 0) for student in students]
        with_attempts = [value for value in attempted if value > 0]
        task_stats.append(
            {
                "task": task,
                "avg_attempts": (sum(with_attempts) / len(with_attempts)) if with_attempts else 0,
                "solved": sum(1 for student in students if (student.pk, task.pk) in completed_map),
            }
        )

    return render(
        request,
        "group_progress.html",
        {
            "group": group,
            "tasks": tasks,
            "matrix": matrix,
            "task_stats": task_stats,
            "stuck_students": stuck_students,
        },
    )


# Комментарий преподавателя к задаче ученика; при сохранении ученику уходит письмо.
@login_required
@require_POST
def save_task_comment(request, group_id, task_id, student_id):
    denied = teacher_required(request)
    if denied:
        return denied
    group = get_object_or_404(StudyGroup, pk=group_id, teacher=request.user)
    task = get_object_or_404(group_tasks(group), pk=task_id)
    student = get_object_or_404(group.students, pk=student_id, is_teacher=False)
    text = request.POST.get("text", "").strip()
    if not text or len(text) > 2000:
        messages.error(request, "Комментарий обязателен и должен быть короче 2000 символов.")
        return redirect("group_progress", group_id=group.pk)
    comment, created = TaskComment.objects.update_or_create(
        task=task,
        student=student,
        defaults={"text": text, "author": request.user},
    )
    SiteNotification.objects.create(
        recipient=student,
        actor=request.user,
        group=group,
        task=task,
        notification_type=SiteNotification.TYPE_COMMENT,
        message=f"Преподаватель {request.user.full_name or request.user.username} прокомментировал задачу «{task.title}».",
    )
    queue_user_email(
        student,
        f"Комментарий к задаче «{task.title}»",
        f"Здравствуйте!\n\nПреподаватель {request.user.full_name or request.user.username} оставил комментарий к задаче «{task.title}»:\n\n{text}\n\nОткройте задачу на сайте, чтобы увидеть его в контексте.",
    )
    if created:
        messages.success(request, "Комментарий сохранён, ученику отправлено уведомление.")
    else:
        messages.success(request, "Комментарий обновлён, ученику отправлено уведомление.")
    return redirect("group_progress", group_id=group.pk)
