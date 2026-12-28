"""JSON API v1 для настольного ПК-клиента (авторизация по Bearer-токену, без CSRF-cookie).

Правила доступа повторяют веб-интерфейс: клиент получает входные данные всех тестов для
локального выполнения, но эталонные ответы (expected_value) остаются на сервере.
Сервер сверяет присланные выводы через local_verify и маскирует скрытые результаты.
"""

import functools
import hmac
import json
import logging
import secrets
from datetime import timedelta

from django.core.cache import cache
from django.db import transaction
from django.db.models import Q
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from . import theme as theme_lib
from .constants import FUNCTION_NAME_RE, SUPPORTED_LANGUAGES
from .models import (
    ApiToken,
    AssignmentDeadline,
    AuthEmailToken,
    GroupInvitation,
    QuizSubmission,
    SiteNotification,
    StudyGroup,
    Submission,
    Task,
    TaskComment,
    TestCase,
    TrustedDevice,
    UserProgress,
)
from .ratelimit import rate_limit
from .selectors import student_stats, visible_modules_for_user, visible_tasks_for_user
from .services.local_verify import build_student_results, sanitize_results
from .tasks import get_test_definitions
from .views import tasks as web_tasks
from .views.auth import _hash_secret, _send_auth_email

logger = logging.getLogger(__name__)

API_PREFIX = "kpc_"


def _json(payload, status=200):
    response = JsonResponse(payload, status=status, json_dumps_params={"ensure_ascii": False})
    response["Cache-Control"] = "no-store"
    return response


def _read_json(request):
    try:
        data = json.loads(request.body or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _user_payload(user):
    return {
        "id": user.pk,
        "username": user.username,
        "email": user.email,
        "full_name": user.full_name or user.username,
        "is_teacher": bool(user.is_teacher or user.is_teacher_coordinator or user.is_superuser),
        "is_superuser": bool(user.is_superuser),
        "theme_mode": user.theme_mode or theme_lib.DEFAULT_MODE,
    }


def _issue_api_token(user, label):
    raw_token = API_PREFIX + secrets.token_urlsafe(32)
    ApiToken.objects.create(
        user=user,
        token_hash=_hash_secret(raw_token),
        prefix=raw_token[:10],
        name=(label or "ПК-клиент")[:200],
    )
    return raw_token


def _touch_trusted_device(user, device_token, label):
    if not device_token or not isinstance(device_token, str) or len(device_token) > 256:
        return
    device, _ = TrustedDevice.objects.update_or_create(
        user=user,
        token_hash=_hash_secret(device_token),
        defaults={
            "label": (label or "ПК-клиент")[:200],
            "expires_at": timezone.now() + timedelta(seconds=30 * 24 * 60 * 60),
        },
    )
    device.save(update_fields=["last_used_at"])


def _is_trusted_device(user, device_token):
    if not device_token or not isinstance(device_token, str) or len(device_token) > 256:
        return False
    device = TrustedDevice.objects.filter(
        user=user, token_hash=_hash_secret(device_token), expires_at__gt=timezone.now()
    ).first()
    if device:
        device.save(update_fields=["last_used_at"])
        return True
    return False


@csrf_exempt
@never_cache
@rate_limit("api_login", limit=10, window_seconds=300)
@require_POST
def auth_login(request):
    data = _read_json(request)
    if data is None:
        return _json({"error": "Некорректный JSON"}, status=400)
    email = str(data.get("email") or "").strip().lower()
    password = data.get("password")
    device_token = data.get("device_token")
    if not email or not isinstance(password, str) or not password:
        return _json({"error": "Введите электронную почту и пароль."}, status=400)

    from django.contrib.auth import authenticate

    user = authenticate(request, username=email, password=password)
    if user is None:
        return _json({"error": "Неверная электронная почта или пароль."}, status=401)
    if not user.email_verified and user.is_superuser:
        user.email_verified = True
        user.save(update_fields=["email_verified"])
    if not user.email_verified:
        return _json({"error": "Сначала подтвердите электронную почту на сайте."}, status=403)

    label = str(data.get("device_name") or "ПК-клиент")[:200]
    if _is_trusted_device(user, device_token):
        token = _issue_api_token(user, label)
        return _json({"status": "ok", "token": token, "user": _user_payload(user)})

    challenge = AuthEmailToken.objects.create(
        user=user,
        token_hash=_hash_secret(secrets.token_urlsafe(32)),
        purpose=AuthEmailToken.PURPOSE_LOGIN,
        expires_at=timezone.now() + timedelta(minutes=10),
    )
    code = f"{secrets.randbelow(1_000_000):06d}"
    cache.set(f"api_login_code:{challenge.pk}", {"code_hash": _hash_secret(code), "attempts": 0}, 600)
    try:
        _send_auth_email(
            user,
            "Код подтверждения входа",
            f"Код для входа: {code}\n\nКод действует 10 минут. Если вы не пытались войти, смените пароль.",
        )
    except Exception:
        logger.exception("Не удалось отправить код подтверждения входа ПК-клиента")
        challenge.delete()
        cache.delete(f"api_login_code:{challenge.pk}")
        return _json({"error": "Не удалось отправить код. Попробуйте позже."}, status=503)

    return _json({"status": "verification_required", "challenge_id": challenge.pk})


@csrf_exempt
@never_cache
@rate_limit("api_verify_login", limit=15, window_seconds=600)
@require_POST
def auth_verify(request):
    data = _read_json(request)
    if data is None:
        return _json({"error": "Некорректный JSON"}, status=400)
    challenge_id = data.get("challenge_id")
    code = str(data.get("code") or "").strip()
    device_token = data.get("device_token")
    label = str(data.get("device_name") or "ПК-клиент")[:200]
    if not challenge_id or not code:
        return _json({"error": "Введите код подтверждения."}, status=400)

    challenge = (
        AuthEmailToken.objects.filter(
            pk=challenge_id,
            purpose=AuthEmailToken.PURPOSE_LOGIN,
            consumed_at__isnull=True,
            expires_at__gt=timezone.now(),
        )
        .select_related("user")
        .first()
    )
    cache_key = f"api_login_code:{challenge_id}"
    entry = cache.get(cache_key)
    if not challenge or not entry or not challenge.user.is_active:
        return _json({"error": "Код истёк или недействителен. Войдите снова."}, status=400)
    if entry["attempts"] >= 5:
        return _json({"error": "Слишком много попыток. Войдите снова, чтобы получить новый код."}, status=400)

    if not hmac.compare_digest(_hash_secret(code), entry["code_hash"]):
        entry["attempts"] += 1
        cache.set(cache_key, entry, 600)
        return _json({"error": "Неверный код подтверждения."}, status=400)

    with transaction.atomic():
        locked = AuthEmailToken.objects.select_for_update().get(pk=challenge.pk)
        if locked.consumed_at or locked.expires_at <= timezone.now():
            return _json({"error": "Код истёк. Войдите снова."}, status=400)
        locked.consumed_at = timezone.now()
        locked.save(update_fields=["consumed_at"])
    cache.delete(cache_key)

    user = challenge.user
    _touch_trusted_device(user, device_token, label)
    token = _issue_api_token(user, label)
    return _json({"status": "ok", "token": token, "user": _user_payload(user)})


def api_token_required(view):
    @functools.wraps(view)
    def wrapper(request, *args, **kwargs):
        auth = request.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            return _json({"error": "Требуется авторизация (Bearer-токен)."}, status=401)
        raw = auth[len("Bearer ") :].strip()
        if not raw or len(raw) > 256:
            return _json({"error": "Некорректный токен."}, status=401)
        token_row = (
            ApiToken.objects.select_related("user").filter(token_hash=_hash_secret(raw), user__is_active=True).first()
        )
        if token_row is None:
            return _json({"error": "Токен недействителен или отозван. Войдите снова."}, status=401)
        now = timezone.now()
        if token_row.last_used_at is None or (now - token_row.last_used_at) > timedelta(minutes=5):
            ApiToken.objects.filter(pk=token_row.pk).update(last_used_at=now)
        request.user = token_row.user
        request.api_token = token_row
        return view(request, *args, **kwargs)

    return wrapper


@csrf_exempt
@never_cache
@require_POST
@api_token_required
def auth_logout(request):
    request.api_token.delete()
    return _json({"success": True})


@csrf_exempt
@never_cache
@api_token_required
def me_view(request):
    unread = SiteNotification.objects.filter(recipient=request.user, is_read=False).count()
    return _json({"user": _user_payload(request.user), "stats": student_stats(request.user), "unread_count": unread})


@csrf_exempt
@never_cache
@require_POST
@api_token_required
def update_theme(request):
    data = _read_json(request)
    mode = theme_lib.normalize_mode((data or {}).get("mode"))
    if not mode:
        return _json({"error": "Недопустимый режим темы."}, status=400)
    if request.user.theme_mode != mode:
        request.user.theme_mode = mode
        request.user.save(update_fields=["theme_mode"])
    return _json({"success": True, "theme_mode": mode})


def _local_tests_payload(task):
    """Входные данные ВСЕХ тестов для локального запуска на ПК — без эталонных ответов.

    Эталоны (``expected_value``) остаются только на сервере и сравниваются с
    присланными клиентом выводами в ``api_verify_local``.
    """
    cases = list(task.cases.all())
    key = "args" if task.execution_mode == Task.EXECUTION_FUNCTION else "input"
    if cases:
        tests = [{"expected": None, "visibility": c.visibility, "points": c.points, key: c.input_data} for c in cases]
    else:
        tests = []
        for c in task.test_cases or []:
            if isinstance(c, dict) and "expected" in c:
                tests.append(
                    {
                        "expected": None,
                        "visibility": c.get("visibility", "public"),
                        "points": c.get("points", 1),
                        key: c.get(key, c.get("input", c.get("args"))),
                    }
                )
    hidden_count = sum(1 for t in tests if t["visibility"] != TestCase.VISIBILITY_PUBLIC)
    return tests, len(tests), hidden_count


@csrf_exempt
@never_cache
@api_token_required
def sync_bundle(request):
    """Полный срез для клиента: пользователь, модули и доступные задачи с открытыми тестами,
    сохранённым кодом, прогрессом, бланком, комментариями, дедлайнами и уведомлениями."""
    user = request.user
    is_staff = user.is_superuser or user.is_teacher or user.is_teacher_coordinator

    module_qs = visible_modules_for_user(user).select_related("created_by").order_by("order", "id")
    modules = list(module_qs)
    module_ids = [m.pk for m in modules]
    tasks = list(
        visible_tasks_for_user(user)
        .filter(module_id__in=module_ids)
        .prefetch_related("cases", "quiz_questions")
        .order_by("order", "id")
    )
    task_ids = [t.pk for t in tasks]
    tasks_by_module = {}
    for t in tasks:
        tasks_by_module.setdefault(t.module_id, []).append(t)

    progress_map = {p.task_id: p for p in UserProgress.objects.filter(user=user, task_id__in=task_ids)}
    quiz_sub_map = {q.task_id: q for q in QuizSubmission.objects.filter(user=user, task_id__in=task_ids)}
    comment_map = (
        {c.task_id: c for c in TaskComment.objects.filter(student=user, task_id__in=task_ids)} if not is_staff else {}
    )

    deadlines = []
    if not is_staff:
        group_ids = list(StudyGroup.objects.filter(students=user).values_list("pk", flat=True))
        deadlines = list(
            AssignmentDeadline.objects.filter(group_id__in=group_ids)
            .filter(Q(module_id__in=module_ids) | Q(task_id__in=task_ids))
            .select_related("group")
        )

    modules_payload = []
    for module in modules:
        module_tasks = tasks_by_module.get(module.pk, [])
        tasks_payload = []
        for t in module_tasks:
            progress = progress_map.get(t.pk)
            completed = bool(progress and progress.completed)
            public_tests, total_tests, hidden_count = _local_tests_payload(t)
            questions = []
            for q in t.quiz_questions.all():
                item = {
                    "id": q.pk,
                    "text": q.text,
                    "options": q.options,
                    "points": q.points,
                }
                if is_staff:
                    item["correct_option"] = q.correct_option
                questions.append(item)

            quiz_sub = quiz_sub_map.get(t.pk)
            nearest_dl = min(
                (dl for dl in deadlines if (dl.task_id == t.pk or (dl.module_id and dl.module_id == module.pk))),
                key=lambda dl: dl.deadline,
                default=None,
            )
            comment = comment_map.get(t.pk)
            completed_at = (
                int(progress.completed_at.timestamp())
                if progress and progress.completed and progress.completed_at
                else None
            )
            tasks_payload.append(
                {
                    "id": t.pk,
                    "title": t.title,
                    "description": t.description,
                    "examples": t.examples,
                    "order": t.order,
                    "execution_mode": t.execution_mode,
                    "allowed_languages": t.allowed_languages or ["python"],
                    "function_name": t.function_name,
                    "function_parameters": t.function_parameters or [],
                    "return_type": t.return_type,
                    "feedback_mode": t.feedback_mode,
                    "completed": completed,
                    "completed_at": completed_at,
                    "saved_code": progress.code_solution if progress else "",
                    "test_cases": public_tests,
                    "total_tests": total_tests,
                    "hidden_test_count": hidden_count,
                    "quiz_questions": questions,
                    "quiz_score": quiz_sub.score if quiz_sub else None,
                    "quiz_max_score": quiz_sub.max_score if quiz_sub else None,
                    "quiz_answers": quiz_sub.answers if quiz_sub else None,
                    "teacher_comment": (
                        {
                            "text": comment.text,
                            "updated_at": timezone.localtime(comment.updated_at).strftime("%d.%m.%Y %H:%M"),
                        }
                        if comment
                        else None
                    ),
                    "deadline_label": (
                        f"{timezone.localtime(nearest_dl.deadline).strftime('%d.%m.%Y %H:%M')} (группа «{nearest_dl.group.name}»)"
                        if nearest_dl
                        else None
                    ),
                }
            )

        done = sum(1 for item in tasks_payload if item["completed"])
        total = len(tasks_payload)
        author = None
        if module.created_by:
            author = module.created_by.full_name or module.created_by.username
        modules_payload.append(
            {
                "id": module.pk,
                "title": module.title,
                "description": module.description,
                "author": author,
                "order": module.order,
                "completed": done,
                "total": total,
                "percent": round(done / total * 100) if total else 0,
                "tasks": tasks_payload,
            }
        )

    notifications = []
    unread_count = SiteNotification.objects.filter(recipient=user, is_read=False).count()
    type_labels = dict(SiteNotification.TYPE_CHOICES)
    recent_notifications = (
        SiteNotification.objects.filter(recipient=user)
        .select_related("group", "invitation__group")
        .order_by("-created_at", "-id")[:50]
    )
    for n in recent_notifications:
        group_name = None
        if n.group:
            group_name = n.group.name
        elif n.invitation and n.invitation.group:
            group_name = n.invitation.group.name
        notifications.append(
            {
                "id": n.pk,
                "type": n.notification_type,
                "type_label": type_labels.get(n.notification_type, "Уведомление"),
                "message": n.message,
                "is_read": n.is_read,
                "timestamp": int(n.created_at.timestamp()),
                "task_id": n.task_id,
                "invitation_id": n.invitation_id,
                "invitation_status": n.invitation.status if n.invitation else None,
                "group_name": group_name,
            }
        )

    return _json(
        {
            "user": _user_payload(user),
            "stats": student_stats(user),
            "modules": modules_payload,
            "notifications": notifications,
            "unread_count": unread_count,
        }
    )


@csrf_exempt
@never_cache
@require_POST
@api_token_required
def api_save_code(request):
    return web_tasks.save_code(request)


@csrf_exempt
@never_cache
@require_POST
@api_token_required
def api_reset_code(request):
    return web_tasks.reset_code(request)


@csrf_exempt
@never_cache
@require_POST
@api_token_required
def api_check_code(request):
    return web_tasks.check_code(request)


@csrf_exempt
@never_cache
@api_token_required
def api_submission_status(request, submission_id):
    submission = Submission.objects.filter(
        pk=submission_id,
        user=request.user,
        task__in=visible_tasks_for_user(request.user),
    ).first()
    if submission is None:
        return _json({"error": "Отправка не найдена."}, status=404)
    payload = {"submission_id": submission.pk, "status": submission.status}
    progress = UserProgress.objects.filter(user=request.user, task=submission.task).first()
    if submission.status == Submission.STATUS_COMPLETED:
        payload.update(
            {
                "all_passed": submission.score == submission.max_score and submission.max_score > 0,
                "results": submission.results,
                "score": submission.score,
                "max_score": submission.max_score,
                "tests_configured": submission.max_score > 0,
                "completed": bool(progress and progress.completed),
                "completed_at": int(progress.completed_at.timestamp())
                if progress and progress.completed and progress.completed_at
                else None,
                "new_completion": bool(
                    progress
                    and progress.completed
                    and progress.completed_at
                    and progress.completed_at >= submission.created_at
                ),
            }
        )
    elif submission.status == Submission.STATUS_FAILED:
        payload["error"] = submission.error_message or "Не удалось проверить решение."
    return _json(payload)


@csrf_exempt
@never_cache
@require_POST
@api_token_required
def api_submit_quiz(request, task_id):
    return web_tasks.submit_quiz(request, task_id=task_id)


@csrf_exempt
@never_cache
@require_POST
@api_token_required
def api_notifications_read(request):
    updated = SiteNotification.objects.filter(recipient=request.user, is_read=False).update(is_read=True)
    return _json({"success": True, "marked": updated})


@csrf_exempt
@never_cache
@require_POST
@api_token_required
def api_respond_invitation(request, invitation_id):
    data = _read_json(request)
    response_value = (data or {}).get("response", "")
    if response_value not in ("accept", "reject"):
        return _json({"error": "Неизвестный ответ на приглашение."}, status=400)

    user = request.user
    with transaction.atomic():
        invitation = (
            GroupInvitation.objects.select_for_update(of=("self",))
            .select_related("group", "invited_by")
            .filter(pk=invitation_id, student=user)
            .first()
        )
        if invitation is None:
            return _json({"error": "Приглашение не найдено."}, status=404)
        if invitation.status != GroupInvitation.STATUS_PENDING:
            return _json({"error": "На это приглашение уже был дан ответ.", "status": invitation.status}, status=409)

        accepted = response_value == "accept"
        invitation.status = GroupInvitation.STATUS_ACCEPTED if accepted else GroupInvitation.STATUS_REJECTED
        invitation.responded_at = timezone.now()
        invitation.save(update_fields=["status", "responded_at"])
        group_name = invitation.group.name
        if accepted:
            invitation.group.students.add(user)
            message = f"Вы вступили в группу «{group_name}»."
        else:
            message = f"Вы отклонили приглашение в группе «{group_name}»."

        SiteNotification.objects.filter(
            recipient=user,
            invitation=invitation,
            notification_type=SiteNotification.TYPE_GROUP_INVITATION,
        ).update(is_read=True)
        if invitation.group.teacher_id:
            verb = "принял" if accepted else "отклонил"
            SiteNotification.objects.create(
                recipient_id=invitation.group.teacher_id,
                actor=user,
                group=invitation.group,
                invitation=invitation,
                notification_type=SiteNotification.TYPE_GROUP_INVITATION_RESPONSE,
                message=f"Ученик {user.full_name or user.username} {verb} приглашение в группу «{group_name}».",
            )
    return _json({"success": True, "message": message})


@csrf_exempt
@never_cache
@api_token_required
def api_notifications_unread_count(request):
    count = SiteNotification.objects.filter(recipient=request.user, is_read=False).count()
    return _json({"unread": count})


@csrf_exempt
@never_cache
@require_POST
@rate_limit("api_verify_local", limit=60, window_seconds=300)
@api_token_required
def api_verify_local(request):
    """Принимает выводы, полученные локальным прогоном на ПК, сверяет с эталонами на сервере
    и обновляет Submission и UserProgress по тем же правилам, что серверный раннер."""
    from django.conf import settings

    if len(request.body) > 6 * 1024 * 1024:
        return _json({"error": "Слишком большой объём результатов проверки (максимум 6 МБ)."}, status=413)
    data = _read_json(request)
    if data is None:
        return _json({"error": "Некорректный JSON"}, status=400)

    task_id = data.get("task_id")
    code = data.get("code")
    language = data.get("language", "python")
    if task_id is None or not isinstance(code, str):
        return _json({"error": "Не указаны задача или код"}, status=400)
    if len(code) > settings.MAX_SUBMISSION_CODE_LENGTH:
        return _json({"error": "Код слишком длинный (максимум 50 000 символов)."}, status=413)
    if language not in SUPPORTED_LANGUAGES:
        return _json({"error": "Выбран неподдерживаемый язык."}, status=400)

    task = visible_tasks_for_user(request.user).filter(pk=task_id).first()
    if task is None:
        return _json({"error": "Задача не найдена или недоступна."}, status=404)
    allowed_languages = task.allowed_languages or ["python"]
    if language not in allowed_languages:
        return _json({"error": "Этот язык не разрешён для задачи."}, status=400)
    if task.execution_mode == Task.EXECUTION_FUNCTION and not FUNCTION_NAME_RE.fullmatch(task.function_name or ""):
        return _json({"error": "Преподаватель не настроил корректное имя проверяемой функции."}, status=400)

    tests = get_test_definitions(task)
    if not tests:
        return _json(
            {
                "error": "Для этой задачи не настроены тесты. Попросите преподавателя добавить их.",
                "tests_configured": False,
            },
            status=400,
        )

    cleaned = sanitize_results(data.get("results"), len(tests))
    if cleaned is None:
        return _json(
            {"error": f"Поле results должно быть списком из {len(tests)} элементов (по числу тестов)."}, status=400
        )

    student_results, score, max_score, all_passed = build_student_results(task, tests, cleaned)
    now = timezone.now()

    with transaction.atomic():
        progress, _ = UserProgress.objects.select_for_update().get_or_create(user=request.user, task=task)
        was_completed = progress.completed
        completed_at = progress.completed_at
        if all_passed and not was_completed:
            completed_at = now
        elif not all_passed:
            completed_at = None
        progress.code_solution = code
        progress.completed = all_passed
        progress.completed_at = completed_at
        progress.save(update_fields=["code_solution", "completed", "completed_at"])

        submission = Submission.objects.create(
            user=request.user,
            task=task,
            language=language,
            code=code,
            status=Submission.STATUS_COMPLETED,
            results=student_results,
            score=score,
            max_score=max_score,
            started_at=now,
            finished_at=now,
        )

    return _json(
        {
            "submission_id": submission.pk,
            "status": Submission.STATUS_COMPLETED,
            "all_passed": all_passed,
            "results": student_results,
            "score": score,
            "max_score": max_score,
            "tests_configured": max_score > 0,
            "completed": all_passed,
            "completed_at": int(completed_at.timestamp()) if completed_at else None,
            "new_completion": bool(all_passed and not was_completed),
        }
    )
