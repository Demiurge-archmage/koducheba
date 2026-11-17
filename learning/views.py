import json
import re
import unicodedata
import hashlib
import secrets
import hmac
from datetime import timedelta
from django.core.mail import send_mail
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.core.validators import validate_email
from django.db.models import F
from difflib import SequenceMatcher
from datetime import datetime

from django.contrib import messages
from django.contrib.auth import authenticate, login, logout, password_validation
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Count, Q
from django.http import HttpResponse, JsonResponse
from django.conf import settings
from django.shortcuts import render, redirect, get_object_or_404
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils import timezone
from django.views.decorators.http import require_POST
from django.views.decorators.cache import never_cache

from .models import User, Module, Task, UserProgress, StudyGroup, TestCase, Submission, GroupInvitation, SiteNotification, AuthEmailToken, TrustedDevice, QuizQuestion, QuizSubmission, AssignmentDeadline, TaskComment
from .tasks import execute_submission, get_test_definitions
from .emails import queue_user_email
from .ratelimit import rate_limit


# Главная страница
def index(request):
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


# Email authentication helpers
DEVICE_COOKIE = "trusted_device"
DEVICE_MAX_AGE = 60 * 60 * 24 * 30  # 30 days

# Квоты на объёмы контента одного преподавателя: защита от случайного
# (или намеренного) заполнения базы; при необходимости меняются здесь.
MAX_MODULES_PER_TEACHER = 50
MAX_TASKS_PER_MODULE = 100
MAX_GROUPS_PER_TEACHER = 50

def _hash_secret(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()

def _send_auth_email(user, subject, body):
    return send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [user.email], fail_silently=False)

def _new_auth_token(user, purpose, lifetime_minutes=30):
    raw = secrets.token_urlsafe(32)
    AuthEmailToken.objects.create(user=user, token_hash=_hash_secret(raw), purpose=purpose, expires_at=timezone.now() + timedelta(minutes=lifetime_minutes))
    return raw

def _device_is_trusted(request, user):
    raw = request.COOKIES.get(DEVICE_COOKIE, "")
    if not raw:
        return False
    token_hash = _hash_secret(raw)
    device = TrustedDevice.objects.filter(user=user, token_hash=token_hash, expires_at__gt=timezone.now()).first()
    if not device:
        return False
    device.save(update_fields=["last_used_at"])
    return True

def _trust_current_device(response, user):
    raw = secrets.token_urlsafe(32)
    TrustedDevice.objects.create(user=user, token_hash=_hash_secret(raw), label="Браузер", expires_at=timezone.now() + timedelta(seconds=DEVICE_MAX_AGE))
    response.set_cookie(DEVICE_COOKIE, raw, max_age=DEVICE_MAX_AGE, httponly=True, secure=not settings.DEBUG, samesite="Lax")
    return response

def _issue_session_email_code(request, user, purpose, subject, intro):
    code = f"{secrets.randbelow(1_000_000):06d}"
    request.session[f"{purpose}_code_hash"] = _hash_secret(code)
    request.session[f"{purpose}_expires"] = (timezone.now() + timedelta(minutes=10)).timestamp()
    request.session[f"{purpose}_attempts"] = 0
    _send_auth_email(user, subject, f"{intro}\n\nКод: {code}\nКод действует 10 минут.")

def _check_session_email_code(request, purpose, code):
    expires = request.session.get(f"{purpose}_expires", 0)
    attempts = int(request.session.get(f"{purpose}_attempts", 0))
    if attempts >= 5 or timezone.now().timestamp() > float(expires or 0):
        return False
    expected = request.session.get(f"{purpose}_code_hash", "")
    if not expected or not hmac.compare_digest(_hash_secret(code), expected):
        request.session[f"{purpose}_attempts"] = attempts + 1
        return False
    for key in (f"{purpose}_code_hash", f"{purpose}_expires", f"{purpose}_attempts"):
        request.session.pop(key, None)
    return True


def _issue_session_email_code(request, user, purpose, subject, intro, recipient=None):
    code = f"{secrets.randbelow(1_000_000):06d}"
    request.session[f"{purpose}_code_hash"] = _hash_secret(code)
    request.session[f"{purpose}_expires"] = (timezone.now() + timedelta(minutes=10)).timestamp()
    request.session[f"{purpose}_attempts"] = 0
    send_mail(subject, f"{intro}\n\nКод: {code}\nКод действует 10 минут.", settings.DEFAULT_FROM_EMAIL, [recipient or user.email], fail_silently=False)


def _check_session_email_code(request, purpose, code):
    expires = request.session.get(f"{purpose}_expires", 0)
    attempts = int(request.session.get(f"{purpose}_attempts", 0))
    if attempts >= 5 or timezone.now().timestamp() > float(expires or 0):
        return False
    expected = request.session.get(f"{purpose}_code_hash", "")
    if not expected or not hmac.compare_digest(_hash_secret(code), expected):
        request.session[f"{purpose}_attempts"] = attempts + 1
        return False
    for key in (f"{purpose}_code_hash", f"{purpose}_expires", f"{purpose}_attempts"):
        request.session.pop(key, None)
    return True


def register(request):
    if request.method != "POST":
        return render(request, "register.html")
    full_name = request.POST.get("full_name", "").strip()
    email = request.POST.get("email", "").strip().lower()
    password = request.POST.get("password", "")
    if not full_name or len(full_name) > 100 or not email or not password:
        messages.error(request, "Заполните имя, электронную почту и пароль.")
        return redirect("register")
    if request.POST.get("personal_data_consent") != "on":
        messages.error(request, "Для регистрации необходимо согласие на обработку персональных данных.")
        return redirect("register")
    try:
        validate_email(email)
    except ValidationError:
        messages.error(request, "Введите корректный адрес электронной почты.")
        return redirect("register")
    if User.objects.filter(Q(username__iexact=email) | Q(email__iexact=email)).exists():
        messages.error(request, "Аккаунт с такой электронной почтой уже существует.")
        return redirect("register")
    candidate = User(username=email, email=email, full_name=full_name)
    try:
        password_validation.validate_password(password, user=candidate)
    except ValidationError as exc:
        for error in exc.messages:
            messages.error(request, error)
        return redirect("register")
    user = None
    try:
        user = User.objects.create_user(username=email, email=email, password=password, full_name=full_name, is_teacher=False, email_verified=False, is_active=True, personal_data_consent_at=timezone.now())
        request.session["registration_user_id"] = user.pk
        _issue_session_email_code(request, user, "registration", "Код подтверждения регистрации",
                                  f"Здравствуйте, {user.full_name}! Введите код на сайте для подтверждения почты.")
        messages.success(request, "Мы отправили шестизначный код на вашу почту.")
        return redirect("verify_email_code")
    except Exception:
        if user:
            user.delete()
        request.session.pop("registration_user_id", None)
        messages.error(request, "Не удалось отправить код. Проверьте настройки почтового сервера и попробуйте снова.")
        return redirect("register")


def verify_email_code(request):
    user = User.objects.filter(pk=request.session.get("registration_user_id"), email_verified=False).first()
    if not user:
        messages.error(request, "Сначала зарегистрируйтесь.")
        return redirect("register")
    if request.method == "POST":
        if not _check_session_email_code(request, "registration", request.POST.get("code", "").strip()):
            messages.error(request, "Код неверен, истёк или превышено число попыток.")
            return render(request, "verify_login.html", {"verification_title": "Подтверждение регистрации"})
        user.email_verified = True
        user.save(update_fields=["email_verified"])
        request.session.pop("registration_user_id", None)
        login(request, user, backend="django.contrib.auth.backends.ModelBackend")
        response = redirect("dashboard")
        _trust_current_device(response, user)
        messages.success(request, "Электронная почта подтверждена. Добро пожаловать!")
        return response
    return render(request, "verify_login.html", {"verification_title": "Подтверждение регистрации"})


@rate_limit("verify_email_code", limit=10, window_seconds=600)
def verify_email_code(request):
    user_id = request.session.get("registration_user_id")
    user = User.objects.filter(pk=user_id, email_verified=False).first()
    if not user:
        messages.error(request, "Сначала зарегистрируйтесь.")
        return redirect("register")
    if request.method == "POST":
        if not _check_session_email_code(request, "registration", request.POST.get("code", "").strip()):
            messages.error(request, "Код неверен, истёк или превышено число попыток.")
            return render(request, "verify_login.html", {"verification_title": "Подтверждение регистрации"})
        user.email_verified = True
        user.save(update_fields=["email_verified"])
        request.session.pop("registration_user_id", None)
        login(request, user, backend="django.contrib.auth.backends.ModelBackend")
        response = redirect("dashboard")
        _trust_current_device(response, user)
        messages.success(request, "Электронная почта подтверждена. Добро пожаловать!")
        return response
    return render(request, "verify_login.html", {"verification_title": "Подтверждение регистрации"})



def verify_email(request, token):
    token_row = AuthEmailToken.objects.filter(token_hash=_hash_secret(token), purpose=AuthEmailToken.PURPOSE_VERIFY_EMAIL, consumed_at__isnull=True, expires_at__gt=timezone.now()).select_related("user").first()
    if not token_row:
        return render(request, "email_auth_result.html", {"title": "Ссылка недействительна", "message": "Ссылка уже использована или срок её действия истёк. Попробуйте зарегистрироваться ещё раз или запросить новое письмо."}, status=400)
    with transaction.atomic():
        token_row = AuthEmailToken.objects.select_for_update().select_related("user").get(pk=token_row.pk)
        if token_row.consumed_at or token_row.expires_at <= timezone.now():
            return render(request, "email_auth_result.html", {"title": "Ссылка недействительна", "message": "Ссылка уже использована или срок её действия истёк."}, status=400)
        token_row.consumed_at = timezone.now()
        token_row.save(update_fields=["consumed_at"])
        user = token_row.user
        user.email_verified = True
        user.save(update_fields=["email_verified"])

    # Переход по одноразовой ссылке подтверждает владение почтой.
    # Поэтому сразу авторизуем пользователя и доверяем этому браузеру,
    # чтобы сразу после подтверждения регистрации не требовать второй код.
    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    response = redirect("dashboard")
    _trust_current_device(response, user)
    messages.success(request, "Электронная почта подтверждена. Добро пожаловать!")
    return response


@rate_limit("verify_login", limit=10, window_seconds=600)
def verify_login(request):
    challenge_id = request.session.get("email_login_challenge")
    if not challenge_id:
        messages.error(request, "Сначала войдите с помощью электронной почты и пароля.")
        return redirect("login")
    challenge = AuthEmailToken.objects.filter(pk=challenge_id, purpose=AuthEmailToken.PURPOSE_LOGIN, consumed_at__isnull=True, expires_at__gt=timezone.now()).select_related("user").first()
    if not challenge:
        request.session.pop("email_login_challenge", None)
        messages.error(request, "Код истёк. Войдите снова, чтобы получить новый.")
        return redirect("login")
    if request.method == "POST":
        attempts = int(request.session.get("email_login_attempts", 0))
        if attempts >= 5:
            request.session.pop("email_login_challenge", None)
            request.session.pop("email_login_code_hash", None)
            request.session.pop("email_login_attempts", None)
            messages.error(request, "Слишком много попыток. Войдите снова, чтобы получить новый код.")
            return redirect("login")
        code = request.POST.get("code", "").strip()
        expected_hash = request.session.get("email_login_code_hash", "")
        if not expected_hash or not hmac.compare_digest(_hash_secret(code), expected_hash):
            request.session["email_login_attempts"] = attempts + 1
            messages.error(request, "Неверный код подтверждения.")
            return render(request, "verify_login.html")
        with transaction.atomic():
            challenge = AuthEmailToken.objects.select_for_update().get(pk=challenge.pk)
            if challenge.consumed_at or challenge.expires_at <= timezone.now():
                messages.error(request, "Код истёк. Войдите снова.")
                return redirect("login")
            challenge.consumed_at = timezone.now()
            challenge.save(update_fields=["consumed_at"])
        user = challenge.user
        login(request, user)
        request.session.pop("email_login_challenge", None)
        request.session.pop("email_login_code_hash", None)
        request.session.pop("email_login_attempts", None)
        next_url = request.session.pop("email_login_next", "")
        if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
            response = redirect(next_url)
        else:
            response = redirect("dashboard")
        _trust_current_device(response, user)
        messages.success(request, f"Вход подтверждён. Добро пожаловать, {user.full_name}!")
        return response
    return render(request, "verify_login.html")


# Внутренняя панель управления пользователями для координатора и суперпользователя.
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
                    if User.objects.exclude(pk=target.pk).filter(Q(username__iexact=username) | Q(email__iexact=username)).exists():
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
                    messages.success(request, f"У пользователя {target.username} сняты права преподавателя. Его материалы и группы не удалены.")
            return redirect("coordinator_panel")
        else:
            messages.error(request, "Неизвестное действие.")
            return redirect("coordinator_panel")

    context = _coordinator_page(request)
    context["posted"] = posted
    return render(request, "coordinator_panel.html", context)


# Вход по электронной почте и паролю; новый браузер подтверждается одноразовым кодом.
@rate_limit("login", limit=10, window_seconds=300)
def login_view(request):
    if request.method != "POST":
        return render(request, "login.html", {"next_url": request.GET.get("next", "")})
    email = request.POST.get("email", "").strip().lower()
    password = request.POST.get("password", "")
    if not email or not password:
        messages.error(request, "Введите электронную почту и пароль.")
        return redirect("login")
    user = authenticate(request, username=email, password=password)
    if user is None:
        messages.error(request, "Неверная электронная почта или пароль.")
        return redirect("login")
    if not user.email_verified and user.is_superuser:
        # The first superuser is provisioned locally via createsuperuser after migration.
        user.email_verified = True
        if not user.email:
            user.email = user.username
        user.save(update_fields=["email_verified", "email"])
    if not user.email_verified:
        messages.error(request, "Сначала подтвердите электронную почту по ссылке из письма.")
        return redirect("login")
    if _device_is_trusted(request, user):
        login(request, user)
        next_url = request.POST.get("next") or request.GET.get("next", "")
        if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
            return redirect(next_url)
        return redirect("dashboard")
    code = f"{secrets.randbelow(1_000_000):06d}"
    challenge = AuthEmailToken.objects.create(user=user, token_hash=_hash_secret(secrets.token_urlsafe(32)), purpose=AuthEmailToken.PURPOSE_LOGIN, expires_at=timezone.now() + timedelta(minutes=10))
    request.session["email_login_challenge"] = challenge.pk
    request.session["email_login_code_hash"] = _hash_secret(code)
    next_url = request.POST.get("next") or request.GET.get("next", "")
    request.session["email_login_next"] = next_url if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()) else ""
    request.session["email_login_attempts"] = 0
    try:
        _send_auth_email(user, "Код подтверждения входа", f"Код для входа: {code}\n\nКод действует 10 минут. Если вы не пытались войти, смените пароль.")
    except Exception:
        challenge.delete()
        request.session.pop("email_login_challenge", None)
        request.session.pop("email_login_code_hash", None)
        request.session.pop("email_login_attempts", None)
        request.session.pop("email_login_next", None)
        messages.error(request, "Не удалось отправить код. Попробуйте позже.")
        return redirect("login")
    return redirect("verify_login")


@login_required
@rate_limit("profile_actions", limit=20, window_seconds=600)
def profile_settings(request):
    if request.method == "POST":
        action = request.POST.get("action", "")
        if action == "save_name":
            # Отображаемое имя меняется сразу, без подтверждения по почте.
            full_name = request.POST.get("full_name", "").strip()
            if not full_name or len(full_name) > 100:
                messages.error(request, "Укажите корректное отображаемое имя.")
                return redirect("profile_settings")
            if full_name == request.user.full_name:
                messages.info(request, "Изменений нет.")
                return redirect("profile_settings")
            request.user.full_name = full_name
            request.user.save(update_fields=["full_name"])
            messages.success(request, "Отображаемое имя обновлено.")
            return redirect("profile_settings")
        if action == "notification_settings":
            request.user.email_notifications = request.POST.get("email_notifications") == "on"
            request.user.save(update_fields=["email_notifications"])
            if request.user.email_notifications:
                messages.success(request, "Информационные письма включены.")
            else:
                messages.success(request, "Информационные письма отключены. Коды входа продолжат приходить.")
            return redirect("profile_settings")
        if action == "delete_account":
            # Удаляем аккаунт по подтверждению паролем. Преподавателю сначала
            # нужно удалить свои группы и модули — иначе они пропадут у учеников
            # каскадно (StudyGroup.teacher и Module.created_by — CASCADE).
            password = request.POST.get("password", "")
            if not request.user.check_password(password):
                messages.error(request, "Неверный пароль. Аккаунт не удалён.")
                return redirect("profile_settings")
            owned_groups = request.user.teaching_groups.count()
            owned_modules = request.user.created_modules.count()
            if owned_groups or owned_modules:
                messages.error(
                    request,
                    f"Нельзя удалить аккаунт: у вас есть {owned_groups} групп и {owned_modules} модулей. "
                    "Сначала удалите их (или попросите координатера снять права преподавателя).",
                )
                return redirect("profile_settings")
            username = request.user.username
            request.user.delete()  # прогресс, отправки и устройства удаляются каскадно.
            logout(request)
            messages.success(request, f"Аккаунт {username} удалён. Данные останутся у преподавателей только в обезличенном виде статистики.")
            return redirect("index")
        if action == "send_code":
            username = request.POST.get("username", "").strip().lower()
            password = request.POST.get("new_password", "")
            try:
                validate_email(username)
            except ValidationError:
                messages.error(request, "Логин должен быть корректной электронной почтой.")
                return redirect("profile_settings")
            username_changed = username != request.user.email
            if username_changed and User.objects.exclude(pk=request.user.pk).filter(Q(username__iexact=username) | Q(email__iexact=username)).exists():
                messages.error(request, "Этот логин уже занят.")
                return redirect("profile_settings")
            if password:
                if request.POST.get("confirm_password", "") != password:
                    messages.error(request, "Пароли не совпадают.")
                    return redirect("profile_settings")
                try:
                    password_validation.validate_password(password, user=request.user)
                except ValidationError as exc:
                    for error in exc.messages:
                        messages.error(request, error)
                    return redirect("profile_settings")
            if not username_changed and not password:
                messages.info(request, "Логин и пароль не изменены — подтверждение не требуется.")
                return redirect("profile_settings")
            request.session["profile_pending"] = {"username": username, "password": password}
            try:
                _issue_session_email_code(request, request.user, "profile", "Код изменения данных аккаунта",
                                          "Подтвердите изменение логина или пароля кодом из письма.")
            except Exception:
                request.session.pop("profile_pending", None)
                messages.error(request, "Не удалось отправить код на текущую почту.")
                return redirect("profile_settings")
            return render(request, "profile_settings.html", {"awaiting_code": True})
        if action in {"confirm", "confirm_new_email"}:
            purpose = "profile_new_email" if action == "confirm_new_email" else "profile"
            if not _check_session_email_code(request, purpose, request.POST.get("code", "").strip()):
                messages.error(request, "Код неверен, истёк или превышено число попыток.")
                return render(request, "profile_settings.html", {"awaiting_code": True, "awaiting_new_email_code": action == "confirm_new_email"})
            pending = request.session.get("profile_pending", {})
            user = request.user
            username = pending.get("username") or user.username
            if action == "confirm" and username != user.email:
                try:
                    _issue_session_email_code(request, user, "profile_new_email", "Подтвердите новый адрес",
                                              "Введите код для подтверждения нового адреса.", recipient=username)
                except Exception:
                    messages.error(request, "Не удалось отправить код на новый адрес.")
                    return render(request, "profile_settings.html", {"awaiting_code": True})
                return render(request, "profile_settings.html", {"awaiting_code": True, "awaiting_new_email_code": True})
            if User.objects.exclude(pk=user.pk).filter(Q(username__iexact=username) | Q(email__iexact=username)).exists():
                request.session.pop("profile_pending", None)
                messages.error(request, "Этот логин уже занят. Повторите изменение.")
                return redirect("profile_settings")
            user.username = username
            user.email = username
            fields = ["username", "email"]
            old_email = user.email
            new_password = pending.get("password", "")
            if new_password:
                user.set_password(new_password)
                fields.append("password")
            user.save(update_fields=fields)
            request.session.pop("profile_pending", None)
            if new_password:
                from django.contrib.auth import update_session_auth_hash
                update_session_auth_hash(request, user)
                # Письмо об изменении пароля уходит на прежний адрес: если аккаунт
                # захватили, владелец заметит это сразу.
                try:
                    send_mail(
                        "Пароль аккаунта КодУчёба изменён",
                        f"Здравствуйте!\n\nПароль вашего аккаунта ({username}) был только что изменён.\n\n"
                        "Если это были не вы, срочно смените пароль в настройках аккаунта.",
                        settings.DEFAULT_FROM_EMAIL,
                        [old_email],
                        fail_silently=False,
                    )
                except Exception:
                    pass
            messages.success(request, "Данные аккаунта обновлены.")
            return redirect("profile_settings")
        if action == "revoke_device":
            TrustedDevice.objects.filter(user=request.user, pk=request.POST.get("device_id", "")).delete()
            messages.success(request, "Устройство удалено из доверенных.")
            return redirect("profile_settings")
        if action == "revoke_other_devices":
            raw = request.COOKIES.get(DEVICE_COOKIE, "")
            others = TrustedDevice.objects.filter(user=request.user)
            if raw:
                others = others.exclude(token_hash=_hash_secret(raw))
            deleted, _ = others.delete()
            messages.success(request, f"Доверенные устройства отозваны: {deleted}. Это устройство остаётся доверенным.")
            return redirect("profile_settings")
    raw = request.COOKIES.get(DEVICE_COOKIE, "")
    devices = TrustedDevice.objects.filter(user=request.user, expires_at__gt=timezone.now()).order_by("-last_used_at")
    return render(request, "profile_settings.html", {
        "trusted_devices": devices,
        "current_device_hash": _hash_secret(raw) if raw else "",
    })


# Выход
@login_required
@require_POST
def logout_view(request):
    logout(request)
    messages.info(request, "Вы вышли из системы")
    return redirect("index")


# Оформление (светлая/тёмная тема)
@require_POST
def set_theme(request):
    """Переключает оформление интерфейса.

    Работает и для гостей (значение кладётся в cookie), и для залогиненных
    пользователей (настройка сохраняется в профиле). Принимается только значение
    из белого списка ``theme.MODES`` — произвольные строки игнорируются, поэтому
    данные пользователя не попадают в разметку и в cookie без проверки.
    """
    from . import theme as theme_lib

    mode = theme_lib.normalize_mode(request.POST.get("mode"))
    if not mode:
        mode = theme_lib.DEFAULT_MODE

    if request.user.is_authenticated:
        if request.user.theme_mode != mode:
            request.user.theme_mode = mode
            request.user.save(update_fields=["theme_mode"])

    redirect_to = request.POST.get("next") or request.META.get("HTTP_REFERER") or reverse("index")
    # Защита от open-redirect: принимаем только относительный путь с этого хоста.
    if not url_has_allowed_host_and_scheme(redirect_to, allowed_hosts=None, require_https=request.is_secure()):
        redirect_to = reverse("index")

    response = redirect(redirect_to)
    return theme_lib.set_theme_cookie(response, mode, request=request)


# Панель управления
DEADLINE_REMINDER_WINDOW = timedelta(hours=24)


def _group_tasks(group):
    """Задачи, доступные группе: назначенные напрямую или через назначенный модуль."""
    return Task.objects.filter(
        Q(groups=group) | (Q(groups__isnull=True) & Q(module__groups=group))
    ).distinct().select_related("module").order_by("module__order", "order", "id")


def _group_deadline_maps(group):
    """Дедлайны назначений группы: ({module_id: deadline}, {task_id: deadline})."""
    module_deadlines = {}
    task_deadlines = {}
    for item in AssignmentDeadline.objects.filter(group=group):
        if item.module_id:
            module_deadlines[item.module_id] = item
        elif item.task_id:
            task_deadlines[item.task_id] = item
    return module_deadlines, task_deadlines


def _save_assignment_deadlines(request, group, kind, assigned_ids, raw_deadlines):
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
                messages.warning(request, "Дедлайн должен быть в будущем — значение для одного из назначений не сохранено.")
                break
            AssignmentDeadline.objects.update_or_create(defaults={"deadline": deadline, "reminder_sent": False}, **lookup)
            break
        else:
            messages.warning(request, f"Дедлайн «{raw}» не распознан — используйте формат ДД.ММ.ГГГГ ЧЧ:ММ.")


def _notify_new_assignments(group, assigned_modules, assigned_tasks, actor):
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
    for kind, title, obj in targets:
        for student in students:
            SiteNotification.objects.create(
                recipient=student,
                actor=actor,
                group=group,
                task=obj if isinstance(obj, Task) else None,
                notification_type=SiteNotification.TYPE_ASSIGNMENT,
                message=f"Преподаватель {actor.full_name or actor.username} назначил {kind} «{title}» в группе «{group.name}».",
            )
    listing = "\n".join(f"- {kind} «{title}»" for kind, title, _ in targets)
    body = (
        f"Здравствуйте!\n\nПреподаватель {actor.full_name or actor.username} назначил новые материалы "
        f"группе «{group.name}»:\n{listing}\n\nОткройте сайт, чтобы приступить к работе."
    )
    for student in students:
        queue_user_email(student, subject, body)


def _send_deadline_reminders():
    """Напоминает ученикам о дедлайнах в пределах суток; вызывается при заходе на дашборд.

    Отдельного планировщика в проекте нет, поэтому проверка выполняется лениво:
    один проход по дедлайнам занимает доли секунды и не мешает отрисовке страницы.
    """
    now = timezone.now()
    soon = AssignmentDeadline.objects.filter(deadline__gt=now, deadline__lte=now + DEADLINE_REMINDER_WINDOW, reminder_sent=False).select_related("group", "module", "task")
    for item in soon:
        if item.module_id:
            tasks = list(_group_tasks(item.group).filter(module=item.module))
            title = f"модуль «{item.module.title}»"
        else:
            tasks = [item.task]
            title = f"задача «{item.task.title}»"
        due = timezone.localtime(item.deadline).strftime("%d.%m.%Y %H:%M")
        for student in item.group.students.filter(is_active=True):
            remaining = [task for task in tasks if not UserProgress.objects.filter(user=student, task=task, completed=True).exists()]
            if not remaining:
                continue
            queue_user_email(
                student,
                f"Дедлайн в группе «{item.group.name}»",
                f"Здравствуйте!\n\nНапоминаем: {title} в группе «{item.group.name}» нужно завершить до {due}.\n"
                f"Осталось задач: {len(remaining)}.\n\nОткройте сайт, чтобы продолжить.",
            )
        item.reminder_sent = True
        item.save(update_fields=["reminder_sent"])


def _student_stats(user):
    """Статистика ученика: стрик активных дней, задач за 12 недель, всего решено."""
    solved_dates = set(
        UserProgress.objects.filter(user=user, completed=True, completed_at__isnull=False)
        .values_list("completed_at__date", flat=True)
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
    return {"streak": streak, "week_counts": week_counts, "solved_total": solved_total, "max_week": max(week_counts) or 1}


@login_required
def dashboard(request):
    # Ленивая рассылка напоминаний о дедлайнах (планировщика в проекте нет).
    try:
        _send_deadline_reminders()
    except Exception:
        pass

    if request.user.is_superuser:
        modules = Module.objects.all().select_related("created_by").annotate(total_tasks=Count("tasks", distinct=True)).order_by("order", "id")
        for module in modules:
            completed = UserProgress.objects.filter(user=request.user, task__module=module, completed=True).exclude(task__test_cases=[]).count()
            module.progress = {"completed": completed, "total": module.total_tasks, "percent": completed / module.total_tasks * 100 if module.total_tasks else 0}
        return render(request, "dashboard.html", {"modules": modules, "is_student_view": False})

    if request.user.is_teacher or request.user.is_teacher_coordinator:
        modules = Module.objects.filter(created_by=request.user).select_related("created_by").annotate(
            total_tasks=Count("tasks", distinct=True),
            completed_tasks=Count("tasks", filter=Q(tasks__user_progress__user=request.user, tasks__user_progress__completed=True) & ~Q(tasks__test_cases=[]), distinct=True),
        ).order_by("order", "id")
        for module in modules:
            module.progress = {"completed": module.completed_tasks, "total": module.total_tasks, "percent": module.completed_tasks / module.total_tasks * 100 if module.total_tasks else 0}
        return render(request, "dashboard.html", {"modules": modules, "is_student_view": False})

    groups = StudyGroup.objects.filter(students=request.user).select_related("teacher").order_by("name", "id")
    group_sections = []
    all_module_ids = set()
    for group in groups:
        task_filter = Q(tasks__groups=group) | (Q(tasks__groups__isnull=True) & Q(groups=group))
        group_modules = Module.objects.filter(Q(groups=group) | Q(tasks__groups=group)).distinct().select_related("created_by").annotate(
            total_tasks=Count("tasks", filter=task_filter, distinct=True),
            completed_tasks=Count(
                "tasks",
                filter=(task_filter & Q(tasks__user_progress__user=request.user, tasks__user_progress__completed=True) & ~Q(tasks__test_cases=[])),
                distinct=True,
            ),
        ).order_by("order", "id")
        for module in group_modules:
            module.progress = {
                "completed": module.completed_tasks,
                "total": module.total_tasks,
                "percent": module.completed_tasks / module.total_tasks * 100 if module.total_tasks else 0,
            }
            all_module_ids.add(module.pk)
        group_sections.append({"group": group, "modules": group_modules})

    return render(request, "dashboard.html", {
        "modules": Module.objects.filter(pk__in=all_module_ids),
        "group_sections": group_sections,
        "is_student_view": True,
        "stats": _student_stats(request.user),
    })

# Просмотр модуля
@login_required
def view_module(request, module_id):
    module = get_object_or_404(visible_modules_for_user(request.user), pk=module_id)
    tasks = visible_tasks_for_user(request.user).filter(module=module)

    completed_task_ids = list(UserProgress.objects.filter(
        user=request.user,
        completed=True,
        task__in=tasks,
    ).exclude(task__test_cases=[]).values_list("task_id", flat=True))
    total_tasks = tasks.count()
    completed_count = len(completed_task_ids)
    progress_percent = round(completed_count / total_tasks * 100) if total_tasks else 0

    assignment_deadlines = {}
    if not (request.user.is_teacher or request.user.is_teacher_coordinator or request.user.is_superuser):
        group_ids = StudyGroup.objects.filter(students=request.user).values_list("pk", flat=True)
        for item in AssignmentDeadline.objects.filter(group_id__in=group_ids).filter(Q(module=module) | Q(task__module=module)).select_related("group"):
            assignment_deadlines[item.task_id or "module"] = item

    return render(request, "module_view.html", {
        "module": module,
        "tasks": tasks,
        "completed_task_ids": completed_task_ids,
        "assignment_deadlines": assignment_deadlines,
        "progress": {
            "completed": completed_count,
            "total": total_tasks,
            "percent": progress_percent,
        },
    })

# Редактор задачи
@login_required
def task_editor(request, task_id):
    task = get_object_or_404(visible_tasks_for_user(request.user), pk=task_id)

    progress = UserProgress.objects.filter(
        user=request.user,
        task=task,
    ).first()

    quiz_questions = list(task.quiz_questions.all())
    quiz_submission = QuizSubmission.objects.filter(user=request.user, task=task).first()
    if quiz_questions and not request.user.is_teacher and not request.user.is_superuser:
        # Тестовый бланк открывается только после успешного решения задачи.
        solved = bool(progress and progress.completed)
    else:
        solved = True

    teacher_comment = None
    nearest_deadline = None
    if not (request.user.is_teacher or request.user.is_teacher_coordinator or request.user.is_superuser):
        teacher_comment = TaskComment.objects.filter(task=task, student=request.user).first()
        group_ids = StudyGroup.objects.filter(students=request.user).values_list("pk", flat=True)
        nearest_deadline = (
            AssignmentDeadline.objects.filter(Q(task=task, group_id__in=group_ids) | Q(module=task.module, group_id__in=group_ids))
            .order_by("deadline")
            .first()
        )

    return render(
        request,
        "task_editor.html",
        {
            "task": task,
            "saved_code": (
                progress.code_solution if progress else ""
            ),
            "quiz_questions": quiz_questions,
            "quiz_submission": quiz_submission,
            "quiz_unlocked": solved,
            "teacher_comment": teacher_comment,
            "deadline": nearest_deadline,
            # Правильные ответы видимы только тем, кто сам составляет бланк (преподаватель),
            # чтобы ученик не мог подсмотреть их в исходном HTML страницы.
            "quiz_answer_key": {
                question.pk: question.correct_option for question in quiz_questions
            } if (request.user.is_teacher or request.user.is_teacher_coordinator or request.user.is_superuser) else {},
        },
    )


# Ответы на тестовый бланк (теоретические вопросы после решения задачи).
@login_required
@require_POST
def submit_quiz(request, task_id):
    task = get_object_or_404(visible_tasks_for_user(request.user), pk=task_id)
    questions = list(task.quiz_questions.all())
    if not questions:
        return JsonResponse({"error": "Для этой задачи нет тестового бланка."}, status=404)
    if not (request.user.is_teacher or request.user.is_superuser):
        progress = UserProgress.objects.filter(user=request.user, task=task, completed=True).exists()
        if not progress:
            return JsonResponse({"error": "Тестовый бланк откроется после успешного решения задачи."}, status=403)

    try:
        data = json.loads(request.body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"error": "Некорректный JSON"}, status=400)

    raw_answers = data.get("answers")
    if not isinstance(raw_answers, dict):
        return JsonResponse({"error": "Поле answers должно быть объектом «id вопроса — номер варианта»."}, status=400)

    question_map = {question.pk: question for question in questions}
    answers = {}
    for key, value in raw_answers.items():
        try:
            question_id = int(key)
            option_index = int(value)
        except (TypeError, ValueError):
            return JsonResponse({"error": "Некорректный формат ответа."}, status=400)
        question = question_map.get(question_id)
        if question is None:
            return JsonResponse({"error": "В бланке отсутствует вопрос с таким идентификатором."}, status=400)
        if not 0 <= option_index < len(question.options):
            return JsonResponse({"error": "Номер варианта выходит за пределы списка вариантов."}, status=400)
        answers[question_id] = option_index

    score = sum(q.points for q in questions if answers.get(q.pk) == q.correct_option)
    max_score = sum(q.points for q in questions)
    passed = bool(questions) and score == max_score
    QuizSubmission.objects.update_or_create(
        user=request.user,
        task=task,
        defaults={
            "answers": {str(q_id): idx for q_id, idx in answers.items()},
            "score": score,
            "max_score": max_score,
            "passed": passed,
        },
    )
    return JsonResponse({
        "score": score,
        "max_score": max_score,
        "passed": passed,
        "total_questions": len(questions),
        "answered": len(answers),
    })


# Проверка кода: пользовательский код никогда не исполняется в процессе Django.
@login_required
@require_POST
def check_code(request):
    try:
        data = json.loads(request.body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"error": "Некорректный JSON"}, status=400)

    task_id = data.get("task_id")
    code = data.get("code")
    language = data.get("language", "python")
    if task_id is None or not isinstance(code, str):
        return JsonResponse({"error": "Не указаны задача или код"}, status=400)
    if len(code) > settings.MAX_SUBMISSION_CODE_LENGTH:
        return JsonResponse({"error": "Код слишком длинный (максимум 50 000 символов)."}, status=413)
    if language not in ("python", "javascript", "csharp", "java", "cpp", "rust"):
        return JsonResponse({"error": "Выбран неподдерживаемый язык."}, status=400)

    task = get_object_or_404(visible_tasks_for_user(request.user), pk=task_id)
    allowed_languages = task.allowed_languages or ["python"]
    if language not in allowed_languages:
        return JsonResponse({"error": "Этот язык не разрешён для задачи."}, status=400)
    if task.execution_mode == Task.EXECUTION_FUNCTION and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", task.function_name or ""):
        return JsonResponse({"error": "Преподаватель не настроил корректное имя проверяемой функции."}, status=400)
    if Submission.objects.filter(user=request.user, status__in=[Submission.STATUS_QUEUED, Submission.STATUS_RUNNING]).count() >= 3:
        return JsonResponse({"error": "У вас уже выполняются проверки. Дождитесь завершения текущих отправок."}, status=429)
    if not get_test_definitions(task):
        return JsonResponse({
            "error": "Для этой задачи не настроены тесты. Попросите преподавателя добавить их.",
            "tests_configured": False,
        }, status=400)

    submission = Submission.objects.create(
        user=request.user,
        task=task,
        language=language,
        code=code,
        status=Submission.STATUS_QUEUED,
    )
    try:
        execute_submission.delay(submission.pk)
    except Exception:
        submission.status = Submission.STATUS_FAILED
        submission.error_message = "Очередь проверки временно недоступна. Попробуйте позже."
        submission.finished_at = timezone.now()
        submission.save(update_fields=["status", "error_message", "finished_at"])
        return JsonResponse({"error": submission.error_message}, status=503)
    return JsonResponse({"submission_id": submission.pk, "status": submission.status}, status=202)


@login_required
@never_cache
def submission_status(request, submission_id):
    submission = get_object_or_404(
        Submission.objects.select_related("task", "user"),
        pk=submission_id,
        user=request.user,
        task__in=visible_tasks_for_user(request.user),
    )
    payload = {"submission_id": submission.pk, "status": submission.status}
    if submission.status == Submission.STATUS_COMPLETED:
        payload.update({
            "all_passed": submission.score == submission.max_score and submission.max_score > 0,
            "results": submission.results,
            "score": submission.score,
            "max_score": submission.max_score,
            "tests_configured": submission.max_score > 0,
        })
        progress = UserProgress.objects.filter(user=request.user, task=submission.task).first()
        payload["new_completion"] = bool(progress and progress.completed and progress.completed_at and progress.completed_at >= submission.created_at)
    elif submission.status == Submission.STATUS_FAILED:
        payload["error"] = submission.error_message or "Не удалось проверить решение."
    response = JsonResponse(payload)
    response["Cache-Control"] = "no-store"
    return response


# Сохранение кода
@login_required
@require_POST
def save_code(request):
    try:
        data = json.loads(request.body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"error": "Некорректный JSON"}, status=400)

    task_id = data.get("task_id")
    code = data.get("code")
    if task_id is None or not isinstance(code, str):
        return JsonResponse({"error": "Не указаны задача или код"}, status=400)
    if len(code) > settings.MAX_SUBMISSION_CODE_LENGTH:
        return JsonResponse({"error": "Код слишком длинный (максимум 50 000 символов)."}, status=413)

    task = get_object_or_404(visible_tasks_for_user(request.user), pk=task_id)
    UserProgress.objects.update_or_create(user=request.user, task=task, defaults={"code_solution": code})
    return JsonResponse({"success": True})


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
    return queryset.filter(
        Q(groups__in=groups)
        | (Q(groups__isnull=True) & Q(module__groups__in=groups))
    ).distinct()


# Проверка роли и владения объектом выполняется на сервере,
# независимо от того, какие кнопки отображены в HTML.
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


def _parse_task_tests(request, execution_mode, expected_output):
    """Validate teacher-authored tests; keep old expected-output forms working."""
    raw = request.POST.get("test_cases_json", "").strip()
    if not raw:
        if execution_mode == Task.EXECUTION_FUNCTION:
            raise ValueError("Для режима функции укажите тесты в JSON.")
        if not expected_output.strip():
            raise ValueError("Укажите ожидаемый вывод или JSON тестов.")
        return [{"input_data": "", "expected_value": expected_output.strip(), "visibility": TestCase.VISIBILITY_PUBLIC, "points": 1}]
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"JSON тестов содержит ошибку: {exc.msg} (позиция {exc.pos}).") from exc
    if not isinstance(parsed, list) or not 1 <= len(parsed) <= 50:
        raise ValueError("Тесты должны быть JSON-списком от 1 до 50 элементов.")
    tests = []
    for index, case in enumerate(parsed, start=1):
        if not isinstance(case, dict) or "expected" not in case:
            raise ValueError(f"Тест №{index}: ожидается объект с полем expected.")
        visibility = case.get("visibility", "public")
        if visibility not in (TestCase.VISIBILITY_PUBLIC, TestCase.VISIBILITY_HIDDEN):
            raise ValueError(f"Тест №{index}: visibility должен быть public или hidden.")
        points = case.get("points", 1)
        if not isinstance(points, int) or isinstance(points, bool) or not 1 <= points <= 100:
            raise ValueError(f"Тест №{index}: points должен быть целым числом от 1 до 100.")
        if execution_mode == Task.EXECUTION_FUNCTION:
            input_data = case.get("args", [])
            if not isinstance(input_data, list):
                raise ValueError(f"Тест №{index}: args должен быть JSON-списком аргументов функции.")
        else:
            input_data = case.get("input", "")
            if not isinstance(input_data, str):
                raise ValueError(f"Тест №{index}: input должен быть строкой для stdin.")
        tests.append({"input_data": input_data, "expected_value": case["expected"], "visibility": visibility, "points": points})
    return tests


def _save_task_tests(task, tests, execution_mode):
    task.cases.all().delete()
    TestCase.objects.bulk_create([
        TestCase(task=task, input_data=item["input_data"], expected_value=item["expected_value"], visibility=item["visibility"], points=item["points"], order=index)
        for index, item in enumerate(tests)
    ])
    # Keep a compatible JSON representation for existing exports and integrations.
    legacy = []
    for item in tests:
        key = "args" if execution_mode == Task.EXECUTION_FUNCTION else "input"
        legacy.append({key: item["input_data"], "expected": item["expected_value"], "visibility": item["visibility"], "points": item["points"]})
    task.test_cases = legacy
    task.save(update_fields=["test_cases"])
    task.user_progress.update(completed=False, completed_at=None)


def _validate_quiz_questions(parsed, *, label="Тестовый бланк", allow_empty=False):
    """Проверяет список вопросов бланка; используется формой задачи и импортом JSON.

    allow_empty=True нужен для импорта из файла: пустой список означает «бланка нет».
    """
    if not isinstance(parsed, list) or (not parsed and not allow_empty) or len(parsed) > 20:
        limit = "от 0 до 20" if allow_empty else "от 1 до 20"
        raise ValueError(f"{label} должен быть JSON-списком {limit} вопросов.")
    questions = []
    for index, item in enumerate(parsed, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"{label}, вопрос №{index}: ожидается объект с полями text, options и correct_option.")
        text = item.get("text")
        options = item.get("options")
        correct_option = item.get("correct_option")
        points = item.get("points", 1)
        if not isinstance(text, str) or not text.strip() or len(text.strip()) > 500:
            raise ValueError(f"{label}, вопрос №{index}: поле text должно быть непустой строкой до 500 символов.")
        if not isinstance(options, list) or not 2 <= len(options) <= 10 or not all(isinstance(opt, str) and opt.strip() for opt in options):
            raise ValueError(f"{label}, вопрос №{index}: options должен быть списком из 2–10 непустых строк-вариантов.")
        if not isinstance(correct_option, int) or isinstance(correct_option, bool) or not 0 <= correct_option < len(options):
            raise ValueError(f"{label}, вопрос №{index}: correct_option — целое число от 0 до {len(options) - 1} (номер правильного варианта).")
        if not isinstance(points, int) or isinstance(points, bool) or not 1 <= points <= 100:
            raise ValueError(f"{label}, вопрос №{index}: points должен быть целым числом от 1 до 100.")
        questions.append({"text": text.strip(), "options": [opt.strip() for opt in options], "correct_option": correct_option, "points": points})
    return questions


def _parse_quiz_questions(request):
    """Разбирает JSON тестового бланка, который преподаватель даёт после решения задачи."""
    raw = request.POST.get("quiz_json", "").strip()
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"JSON тестового бланка содержит ошибку: {exc.msg} (позиция {exc.pos}).") from exc
    return _validate_quiz_questions(parsed)


def _save_quiz_questions(task, questions):
    task.quiz_questions.all().delete()
    QuizQuestion.objects.bulk_create([
        QuizQuestion(
            task=task,
            text=item["text"],
            options=item["options"],
            correct_option=item["correct_option"],
            points=item["points"],
            order=index,
        )
        for index, item in enumerate(questions)
    ])


def _quiz_form_json(task):
    """Сериализует бланк задачи обратно в редактируемый JSON (без индексов в correct_option-подсказках)."""
    questions = list(task.quiz_questions.all()) if task and task.pk else []
    if not questions:
        return ""
    return json.dumps(
        [
            {"text": q.text, "options": q.options, "correct_option": q.correct_option, "points": q.points}
            for q in questions
        ],
        ensure_ascii=False,
        indent=2,
    )


def _task_form_context(task, module=None):
    cases = list(task.cases.all()) if task and task.pk else []
    serialized = []
    for case in cases:
        item = {"expected": case.expected_value, "visibility": case.visibility, "points": case.points}
        item["args" if task.execution_mode == Task.EXECUTION_FUNCTION else "input"] = case.input_data
        serialized.append(item)
    if not serialized and task and task.test_cases:
        serialized = task.test_cases
    return {
        "task": task,
        "module": module or (task.module if task and task.pk else None),
        "form_values": {
            "title": task.title if task else "",
            "description": task.description if task else "",
            "examples": task.examples if task else "",
            "execution_mode": task.execution_mode if task else Task.EXECUTION_PROGRAM,
            "function_name": task.function_name if task else "",
            "function_parameters": json.dumps(task.function_parameters if task and task.function_parameters else [], ensure_ascii=False),
            "return_type": task.return_type if task else "any",
            "feedback_mode": task.feedback_mode if task else Task.FEEDBACK_DETAILED,
            "expected_output": cases[0].expected_value if cases and cases[0].expected_value is not None else "",
            "test_cases_json": json.dumps(serialized, ensure_ascii=False, indent=2) if serialized else "",
            "quiz_json": _quiz_form_json(task),
        },
        "test_cases_json": json.dumps(serialized, ensure_ascii=False, indent=2) if serialized else "",
        "quiz_json": _quiz_form_json(task),
        "expected_output": cases[0].expected_value if cases and cases[0].expected_value is not None else "",
        "allowed_languages": task.allowed_languages if task and task.allowed_languages else ["python", "javascript", "csharp", "java", "cpp", "rust"],
        "function_parameters_json": json.dumps(task.function_parameters if task and task.function_parameters else [], ensure_ascii=False),
    }


def _add_task_context(module, *, allowed_languages=None):
    """Контекст пустой формы новой задачи: все переменные шаблона заданы явно,
    чтобы Django не падал с VariableDoesNotExist при GET-запросе."""
    defaults = {
        "title": "",
        "description": "",
        "examples": "",
        "execution_mode": Task.EXECUTION_PROGRAM,
        "function_name": "",
        "function_parameters": "[]",
        "return_type": "any",
        "feedback_mode": Task.FEEDBACK_DETAILED,
        "expected_output": "",
        "test_cases_json": "",
        "quiz_json": "",
    }
    return {
        "module": module,
        "task": None,
        "allowed_languages": allowed_languages or ["python", "javascript", "csharp", "java", "cpp", "rust"],
        "form_values": defaults,
        "test_cases_json": "",
        "quiz_json": "",
        "expected_output": "",
        "function_parameters_json": "[]",
    }


# Создание модуля
@login_required
def create_module(request):
    denied = teacher_required(request)
    if denied:
        return denied

    if request.method != "POST":
        return render(request, "create_module.html")

    title = request.POST.get("title", "").strip()
    description = request.POST.get("description", "")

    if not title or len(title) > 200:
        messages.error(request, "Введите название модуля длиной от 1 до 200 символов.")
        return redirect("create_module")

    if Module.objects.filter(created_by=request.user).count() >= MAX_MODULES_PER_TEACHER:
        messages.error(request, f"Достигнут лимит: не больше {MAX_MODULES_PER_TEACHER} модулей у одного преподавателя.")
        return redirect("create_module")

    Module.objects.create(
        title=title,
        description=description.strip(),
        created_by=request.user,
        order=(Module.objects.order_by("-order").values_list("order", flat=True).first() or 0) + 1,
    )

    messages.success(request, f'Модуль "{title}" создан!')
    return redirect("dashboard")


# Добавление задачи
@login_required
def add_task(request, module_id):
    denied = teacher_required(request)
    if denied:
        return denied
    module = owned_module_or_404(request, module_id)
    if request.method != "POST":
        return render(request, "add_task.html", _add_task_context(module))
    if module.tasks.count() >= MAX_TASKS_PER_MODULE:
        messages.error(request, f"В модуле не может быть больше {MAX_TASKS_PER_MODULE} задач.")
        return redirect("view_module", module_id=module.pk)

    title = request.POST.get("title", "").strip()
    description = request.POST.get("description", "").strip()
    examples = request.POST.get("examples", "")
    execution_mode = request.POST.get("execution_mode", Task.EXECUTION_PROGRAM)
    function_name = request.POST.get("function_name", "").strip()
    return_type = request.POST.get("return_type", "any")
    feedback_mode = request.POST.get("feedback_mode", Task.FEEDBACK_DETAILED)
    allowed_languages = [lang for lang in request.POST.getlist("allowed_languages") if lang in ("python", "javascript", "csharp", "java", "cpp", "rust")]
    expected_output = request.POST.get("expected_output", "")

    try:
        if not title or len(title) > 200 or not description:
            raise ValueError("Укажите название (до 200 символов) и условие задачи.")
        if execution_mode not in (Task.EXECUTION_PROGRAM, Task.EXECUTION_FUNCTION):
            raise ValueError("Выбран неизвестный режим проверки.")
        if not allowed_languages:
            raise ValueError("Выберите хотя бы один язык программирования.")
        if execution_mode == Task.EXECUTION_FUNCTION and (not bool(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", function_name)) or len(function_name) > 100):
            raise ValueError("Для режима функции укажите корректное имя функции, например sum_numbers.")
        if return_type not in ("any", "number", "string", "boolean", "array", "object", "null"):
            raise ValueError("Выбран неизвестный тип результата функции.")
        if feedback_mode not in (Task.FEEDBACK_DETAILED, Task.FEEDBACK_SUMMARY):
            raise ValueError("Выбран неизвестный режим обратной связи.")
        tests = _parse_task_tests(request, execution_mode, expected_output)
        quiz_questions = _parse_quiz_questions(request)
        params_raw = request.POST.get("function_parameters", "[]").strip() or "[]"
        function_parameters = json.loads(params_raw)
        if not isinstance(function_parameters, list) or not all(isinstance(item, str) for item in function_parameters):
            raise ValueError("Параметры функции должны быть JSON-списком строк.")
    except (ValueError, json.JSONDecodeError) as exc:
        messages.error(request, str(exc))
        context = _add_task_context(module, allowed_languages=allowed_languages)
        context["form_values"] = request.POST
        context["quiz_json"] = request.POST.get("quiz_json", "")
        return render(request, "add_task.html", context)

    task = Task.objects.create(
        title=title, description=description, examples=examples, module=module,
        order=module.tasks.count(), allowed_languages=allowed_languages,
        execution_mode=execution_mode, function_name=function_name,
        function_parameters=function_parameters, return_type=return_type,
        feedback_mode=feedback_mode,
    )
    _save_task_tests(task, tests, execution_mode)
    _save_quiz_questions(task, quiz_questions)
    messages.success(request, "Задача добавлена!")
    return redirect("view_module", module_id=module.id)


# Импорт учебных материалов из JSON (модуля целиком или одной задачи в модуль)
MAX_UPLOAD_BYTES = 2 * 1024 * 1024


def _read_json_upload(uploaded_file):
    """Безопасно разбирает загруженный .json файл: расширение, размер, кодировка, синтаксис."""
    if not uploaded_file or not getattr(uploaded_file, "name", ""):
        raise ValueError("Файл не выбран")
    if not uploaded_file.name.lower().endswith(".json"):
        raise ValueError("Пожалуйста, загрузите файл в формате JSON")
    if uploaded_file.size > MAX_UPLOAD_BYTES:
        raise ValueError("Размер файла не должен превышать 2 МБ")
    raw = uploaded_file.read()
    if isinstance(raw, bytes):
        try:
            raw = raw.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ValueError("Файл должен быть сохранён в кодировке UTF-8") from exc
    if not raw.strip():
        raise ValueError("Файл пуст")
    return json.loads(raw)


def _read_upload(request):
    """Безопасно читает загруженный .json файл (модуль или задача) из формы."""
    return _read_json_upload(request.FILES.get("module_file") or request.FILES.get("task_file"))

def _validate_task_payload(task_data, *, index=None):
    """Проверяет описание задачи из JSON; возвращает словарь с безопасными значениями."""
    where = f"Задача №{index}: " if index is not None else ""
    if not isinstance(task_data, dict):
        raise ValueError(f"{where}описание задачи должно быть JSON-объектом")

    task_title = task_data.get("title", "Новая задача")
    task_description = task_data.get("description", "")
    task_examples = task_data.get("examples", "")
    test_cases = task_data.get("test_cases", [])
    task_order = task_data.get("order", index if index is not None else 0)

    if not isinstance(task_title, str) or not task_title.strip() or len(task_title.strip()) > 200:
        raise ValueError(f"{where}название задачи должно содержать от 1 до 200 символов")
    if not isinstance(task_description, str) or not isinstance(task_examples, str):
        raise ValueError(f"{where}описание и примеры задачи должны быть текстом")
    if not isinstance(test_cases, list) or not all(
        isinstance(case, dict)
        and "expected" in case
        and isinstance(case["expected"], (str, int, float, bool, list, dict, type(None)))
        for case in test_cases
    ):
        raise ValueError(f"{where}test_cases должен быть списком тестов с JSON-полем expected")
    if not isinstance(task_order, int) or isinstance(task_order, bool):
        raise ValueError(f"{where}порядок задачи должен быть целым числом")

    execution_mode = task_data.get("execution_mode", Task.EXECUTION_PROGRAM)
    allowed_languages = task_data.get("allowed_languages", ["python", "javascript", "csharp", "java", "cpp", "rust"])
    function_name = task_data.get("function_name", "")
    function_parameters = task_data.get("function_parameters", [])
    return_type = task_data.get("return_type", "any")
    feedback_mode = task_data.get("feedback_mode", Task.FEEDBACK_DETAILED)
    quiz_questions = task_data.get("quiz_questions", [])
    if execution_mode not in (Task.EXECUTION_PROGRAM, Task.EXECUTION_FUNCTION):
        raise ValueError(f"{where}execution_mode должен быть program или function")
    if not isinstance(allowed_languages, list) or not allowed_languages or any(lang not in ("python", "javascript", "csharp", "java", "cpp", "rust") for lang in allowed_languages):
        raise ValueError(f"{where}allowed_languages должен содержать один или несколько поддерживаемых языков: python, javascript, csharp, java, cpp, rust")
    if execution_mode == Task.EXECUTION_FUNCTION and (not isinstance(function_name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", function_name)):
        raise ValueError(f"{where}для режима function требуется корректный function_name")
    if not isinstance(function_parameters, list) or not all(isinstance(item, str) for item in function_parameters):
        raise ValueError(f"{where}function_parameters должен быть списком строк")
    if return_type not in ("any", "number", "string", "boolean", "array", "object", "null"):
        raise ValueError(f"{where}недопустимый return_type")
    if feedback_mode not in (Task.FEEDBACK_DETAILED, Task.FEEDBACK_SUMMARY):
        raise ValueError(f"{where}недопустимый feedback_mode")
    # Бланк необязателен: пустой список означает «бланка нет», всё остальное проходит ту же валидацию, что и форма.
    validated_quiz = _validate_quiz_questions(quiz_questions, label=f"{where}тестовый бланк", allow_empty=True)

    return {
        "title": task_title.strip(),
        "description": task_description,
        "examples": task_examples,
        "test_cases": test_cases,
        "order": task_order,
        "execution_mode": execution_mode,
        "allowed_languages": allowed_languages,
        "function_name": function_name,
        "function_parameters": function_parameters,
        "return_type": return_type,
        "feedback_mode": feedback_mode,
        "quiz_questions": validated_quiz,
    }


def _create_tasks_from_payload(validated_tasks, module):
    """Создаёт задачи (тесты и тестовые бланки) из уже проверенного списка задач."""
    tasks = [
        Task(
            title=item["title"], description=item["description"],
            examples=item["examples"], test_cases=item["test_cases"], module=module,
            order=item["order"], allowed_languages=item["allowed_languages"],
            execution_mode=item["execution_mode"], function_name=item["function_name"],
            function_parameters=item["function_parameters"], return_type=item["return_type"],
            feedback_mode=item["feedback_mode"],
        )
        for item in validated_tasks
    ]
    Task.objects.bulk_create(tasks)
    for task, item in zip(tasks, validated_tasks):
        converted = []
        for case in item["test_cases"]:
            if task.execution_mode == Task.EXECUTION_FUNCTION:
                input_data = case.get("args", [])
                if not isinstance(input_data, list):
                    raise ValueError(f"Для функциональных тестов args должен быть списком (задача «{task.title}»)")
            else:
                input_data = case.get("input", "")
                if not isinstance(input_data, str):
                    raise ValueError(f"Для программных тестов input должен быть строкой (задача «{task.title}»)")
            visibility = case.get("visibility", TestCase.VISIBILITY_PUBLIC)
            points = case.get("points", 1)
            if visibility not in (TestCase.VISIBILITY_PUBLIC, TestCase.VISIBILITY_HIDDEN) or not isinstance(points, int) or isinstance(points, bool) or not 1 <= points <= 100:
                raise ValueError(f"Проверьте visibility и points в тестах задачи «{task.title}»")
            converted.append({"input_data": input_data, "expected_value": case["expected"], "visibility": visibility, "points": points})
        if converted:
            _save_task_tests(task, converted, task.execution_mode)
        if item["quiz_questions"]:
            _save_quiz_questions(task, item["quiz_questions"])
    return tasks


@login_required
@require_POST
def upload_json(request):
    denied = teacher_required(request)
    if denied:
        return denied

    try:
        data = _read_upload(request)
        if not isinstance(data, dict):
            raise ValueError("Корень JSON должен быть объектом")

        task_data_list = data.get("tasks", [])
        if not isinstance(task_data_list, list):
            raise ValueError("Поле tasks должно быть списком")
        if len(task_data_list) > 100:
            raise ValueError("В модуле не может быть больше 100 задач")

        with transaction.atomic():
            module_title = data.get("title", "Новый модуль")
            module_description = data.get("description", "")
            if not isinstance(module_title, str) or not module_title.strip() or len(module_title.strip()) > 200:
                raise ValueError("Название модуля должно содержать от 1 до 200 символов")
            if not isinstance(module_description, str):
                raise ValueError("Описание модуля должно быть текстом")

            module = Module.objects.create(
                title=module_title.strip(),
                description=module_description,
                created_by=request.user,
                order=(Module.objects.order_by("-order").values_list("order", flat=True).first() or 0) + 1,
            )

            validated_tasks = [_validate_task_payload(task_data, index=index) for index, task_data in enumerate(task_data_list)]
            tasks = _create_tasks_from_payload(validated_tasks, module)

        messages.success(
            request,
            f'Модуль "{module.title}" загружен '
            f'с {len(tasks)} задачами!',
        )

    except (
        json.JSONDecodeError,
        UnicodeDecodeError,
        ValueError,
        TypeError,
    ) as exc:
        messages.error(request, f"Ошибка загрузки файла: {exc}")
    except Exception:
        messages.error(request, "Не удалось загрузить модуль")

    return redirect("dashboard")


def _task_export_payload(task):
    """Собирает полное описание задачи в формате, который можно снова импортировать."""
    cases = list(task.cases.all())
    test_cases = []
    for case in cases:
        item = {"expected": case.expected_value, "visibility": case.visibility, "points": case.points}
        key = "args" if task.execution_mode == Task.EXECUTION_FUNCTION else "input"
        item[key] = case.input_data
        test_cases.append(item)
    if not test_cases and task.test_cases:
        # Старые задачи без TestCase-строк: выгружаем то, что лежит в legacy-поле.
        test_cases = [case for case in task.test_cases if isinstance(case, dict)]

    payload = {
        "title": task.title,
        "description": task.description,
        "examples": task.examples,
        "execution_mode": task.execution_mode,
        "allowed_languages": task.allowed_languages or ["python"],
        "return_type": task.return_type,
        "feedback_mode": task.feedback_mode,
        "order": task.order,
        "test_cases": test_cases,
    }
    if task.execution_mode == Task.EXECUTION_FUNCTION:
        payload["function_name"] = task.function_name
        payload["function_parameters"] = task.function_parameters or []
    questions = list(task.quiz_questions.all())
    if questions:
        payload["quiz_questions"] = [
            {"text": q.text, "options": q.options, "correct_option": q.correct_option, "points": q.points}
            for q in questions
        ]
    return payload


def _task_json_filename(task):
    """Короткое имя файла для выгрузки: латиница/кириллица, цифры и дефисы."""
    slug = re.sub(r"[^A-Za-z0-9а-яА-ЯёЁ_-]+", "-", task.title).strip("-").lower()[:60]
    return f"task-{slug or task.pk}.json"


@login_required
@never_cache
def download_task_json(request, task_id):
    """Выдаёт JSON с полным описанием задачи — его можно загрузить обратно или в другой модуль."""
    denied = teacher_required(request)
    if denied:
        return denied
    task = owned_task_or_404(request, task_id)
    body = json.dumps(_task_export_payload(task), ensure_ascii=False, indent=2)
    response = HttpResponse(body, content_type="application/json; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{_task_json_filename(task)}"'
    return response


# Загрузка одной задачи в модуль из JSON
@login_required
@require_POST
def upload_task_json(request, module_id):
    denied = teacher_required(request)
    if denied:
        return denied
    module = owned_module_or_404(request, module_id)

    try:
        if module.tasks.count() >= MAX_TASKS_PER_MODULE:
            raise ValueError(f"В модуле не может быть больше {MAX_TASKS_PER_MODULE} задач")
        data = _read_upload(request)
        if not isinstance(data, dict):
            raise ValueError("Корень JSON должен быть объектом с описанием задачи")
        if "tasks" in data:
            raise ValueError("Этот файл описывает целый модуль. Для импорта модуля используйте загрузку на странице «Учебные модули».")
        # Файл, выгруженный из другой задачи, может лежать в обёртке {"task": {...}}.
        task_data = data["task"] if "task" in data else data

        with transaction.atomic():
            validated = _validate_task_payload(task_data)
            validated["order"] = module.tasks.count()  # Порядок задаём сами, чтобы задача встала последней.
            _create_tasks_from_payload([validated], module)

        # Ответы бланка не возвращаем в сообщение — они выводятся на странице редактирования задачи.
        messages.success(request, f'Задача «{validated["title"]}» добавлена в модуль.')
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError, TypeError) as exc:
        messages.error(request, f"Ошибка загрузки файла задачи: {exc}")
    except Exception:
        messages.error(request, "Не удалось загрузить задачу")

    return redirect("view_module", module_id=module.id)


# Редактирование модуля
@login_required
@require_POST
def delete_module(request, module_id):
    denied = teacher_required(request)
    if denied:
        return denied
    module = owned_module_or_404(request, module_id)
    title = module.title
    module.delete()  # Связанные задачи и прогресс удаляются каскадно.
    messages.success(request, f'Модуль «{title}» и его задачи удалены.')
    return redirect("dashboard")


@login_required
def edit_module(request, module_id):
    denied = teacher_required(request)
    if denied:
        return denied
    module = owned_module_or_404(request, module_id)
    if request.method == "POST":
        title = request.POST.get("title", "").strip()
        description = request.POST.get("description", "").strip()
        if not title or len(title) > 200:
            messages.error(request, "Название обязательно и должно быть не длиннее 200 символов.")
        else:
            module.title = title
            module.description = description
            module.save(update_fields=["title", "description"])
            messages.success(request, "Модуль обновлён.")
            return redirect("view_module", module_id=module.id)
    return render(request, "edit_module.html", {"module": module})


@login_required
def edit_task(request, task_id):
    denied = teacher_required(request)
    if denied:
        return denied
    task = owned_task_or_404(request, task_id)
    if request.method == "POST":
        title = request.POST.get("title", "").strip()
        description = request.POST.get("description", "").strip()
        examples = request.POST.get("examples", "").strip()
        execution_mode = request.POST.get("execution_mode", task.execution_mode)
        function_name = request.POST.get("function_name", "").strip()
        return_type = request.POST.get("return_type", task.return_type)
        feedback_mode = request.POST.get("feedback_mode", task.feedback_mode)
        allowed_languages = [lang for lang in request.POST.getlist("allowed_languages") if lang in ("python", "javascript", "csharp", "java", "cpp", "rust")]
        expected_output = request.POST.get("expected_output", "")
        try:
            if not title or len(title) > 200 or not description:
                raise ValueError("Укажите название (до 200 символов) и условие задачи.")
            if execution_mode not in (Task.EXECUTION_PROGRAM, Task.EXECUTION_FUNCTION):
                raise ValueError("Выбран неизвестный режим проверки.")
            if execution_mode == Task.EXECUTION_FUNCTION and (not bool(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", function_name)) or len(function_name) > 100):
                raise ValueError("Укажите корректное имя функции.")
            if not allowed_languages:
                raise ValueError("Выберите хотя бы один язык программирования.")
            if return_type not in ("any", "number", "string", "boolean", "array", "object", "null"):
                raise ValueError("Выбран неизвестный тип результата функции.")
            if feedback_mode not in (Task.FEEDBACK_DETAILED, Task.FEEDBACK_SUMMARY):
                raise ValueError("Выбран неизвестный режим обратной связи.")
            tests = _parse_task_tests(request, execution_mode, expected_output)
            quiz_questions = _parse_quiz_questions(request)
            params_raw = request.POST.get("function_parameters", "[]").strip() or "[]"
            function_parameters = json.loads(params_raw)
            if not isinstance(function_parameters, list) or not all(isinstance(item, str) for item in function_parameters):
                raise ValueError("Параметры функции должны быть JSON-списком строк.")
        except (ValueError, json.JSONDecodeError) as exc:
            messages.error(request, str(exc))
            context = _task_form_context(task)
            context["form_values"] = request.POST
            return render(request, "edit_task.html", context)

        task.title = title
        task.description = description
        task.examples = examples
        task.allowed_languages = allowed_languages
        task.execution_mode = execution_mode
        task.function_name = function_name
        task.function_parameters = function_parameters
        task.return_type = return_type
        task.feedback_mode = feedback_mode
        task.save()
        _save_task_tests(task, tests, execution_mode)
        _save_quiz_questions(task, quiz_questions)
        messages.success(request, "Задача обновлена. Статус выполнения сброшен для всех учеников.")
        return redirect("view_module", module_id=task.module_id)
    context = _task_form_context(task)
    context["expected_output"] = str(task.test_cases[0].get("expected", "")) if task.test_cases and isinstance(task.test_cases[0], dict) else ""
    return render(request, "edit_task.html", context)


@login_required
@require_POST
def delete_task(request, task_id):
    denied = teacher_required(request)
    if denied:
        return denied
    task = owned_task_or_404(request, task_id)
    module_id = task.module_id
    title = task.title
    task.delete()  # Прогресс по задаче удаляется каскадно.
    messages.success(request, f'Задача «{title}» удалена.')
    return redirect("view_module", module_id=module_id)


def _normalize_student_search(value):
    """Нормализует поисковую строку с поддержкой Unicode и русской «ё»."""
    value = unicodedata.normalize("NFKC", value or "").casefold().replace("ё", "е")
    return " ".join(value.split())


def _student_search_rank(query, query_parts, username, full_name, combined, user_id, numeric_id):
    """Возвращает приоритет совпадения; меньшее число означает более точный результат."""
    if numeric_id is not None and user_id == numeric_id:
        return 0
    if query == username or query == full_name:
        return 1
    if username.startswith(query) or full_name.startswith(query):
        return 2
    if query in username or query in full_name:
        return 3

    # Все слова запроса должны встретиться в имени/логине, порядок не важен.
    if query_parts and all(part in combined for part in query_parts):
        return 4

    # Допускаем небольшие опечатки только для достаточно длинных запросов.
    if numeric_id is None and len(query) >= 4:
        searchable_fields = [username, full_name]
        tokens = combined.split()
        best_ratio = max(
            [SequenceMatcher(None, query, field).ratio() for field in searchable_fields if field]
            + [SequenceMatcher(None, query, token).ratio() for token in tokens if token]
            + [0.0]
        )
        if best_ratio >= 0.78:
            return 5
    return None


def _search_students_for_group(group, query, limit=30):
    """Возвращает ранжированных учеников, ещё не состоящих в указанной группе."""
    normalized_query = _normalize_student_search(query)
    if not normalized_query:
        return []

    query_parts = normalized_query.split()
    existing_student_ids = set(group.students.values_list("pk", flat=True))
    existing_student_ids.update(GroupInvitation.objects.filter(group=group, status=GroupInvitation.STATUS_PENDING).values_list("student_id", flat=True))
    candidates = User.objects.filter(is_teacher=False, is_teacher_coordinator=False, is_superuser=False, is_active=True).only(
        "id", "username", "full_name"
    )
    numeric_id = int(normalized_query) if normalized_query.isdecimal() else None
    ranked_results = []

    # casefold() обрабатывает кириллицу корректно независимо от СУБД.
    for candidate in candidates.iterator():
        if candidate.pk in existing_student_ids:
            continue
        username = _normalize_student_search(candidate.username)
        full_name = _normalize_student_search(candidate.full_name)
        combined = f"{full_name} {username}".strip()
        rank = _student_search_rank(
            normalized_query, query_parts, username, full_name,
            combined, candidate.pk, numeric_id,
        )
        if rank is not None:
            ranked_results.append((rank, full_name, username, candidate))

    ranked_results.sort(key=lambda item: (item[0], item[1], item[2], item[3].pk))
    return [item[3] for item in ranked_results[:limit]]


@login_required
def notifications(request):
    notification_list = SiteNotification.objects.filter(recipient=request.user).select_related("actor", "group", "invitation")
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
            pk=invitation_id, student=request.user,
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
            recipient=request.user, invitation=invitation,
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
            messages.error(request, f"Достигнут лимит: не больше {MAX_GROUPS_PER_TEACHER} групп у одного преподавателя.")
        else:
            group = StudyGroup.objects.create(
                name=name,
                description=description,
                teacher=request.user,
            )
            messages.success(request, f'Группа «{group.name}» создана.')
            return redirect("study_group_detail", group_id=group.id)

    groups = StudyGroup.objects.filter(teacher=request.user).annotate(
        student_count=Count("students", distinct=True)
    )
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
                _save_assignment_deadlines(request, group, "module", ids, request.POST.dict())
                messages.success(request, "Список модулей группы обновлён.")
                new_modules = [module for module in selected if module.pk not in previous_ids]
                if new_modules:
                    _notify_new_assignments(group, new_modules, [], request.user)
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
                _save_assignment_deadlines(request, group, "task", ids, request.POST.dict())
                messages.success(request, "Список задач группы обновлён.")
                new_tasks = [task for task in selected if task.pk not in previous_ids]
                if new_tasks:
                    _notify_new_assignments(group, [], new_tasks, request.user)
            return redirect("study_group_detail", group_id=group.pk)

    query = request.GET.get("q", "").strip()
    search_results = _search_students_for_group(group, query) if query else []
    assigned_module_ids = set(group.modules.values_list("pk", flat=True))
    assigned_task_ids = set(group.tasks.values_list("pk", flat=True))
    module_deadlines, task_deadlines = _group_deadline_maps(group)

    return render(request, "study_group_detail.html", {
        "study_group": group,
        "students": group.students.order_by("full_name", "username"),
        "pending_invitations": group.invitations.filter(status=GroupInvitation.STATUS_PENDING).select_related("student").order_by("-created_at"),
        "query": query,
        "search_results": search_results,
        "available_modules": owned_modules,
        "available_tasks": owned_tasks,
        "assigned_module_ids": assigned_module_ids,
        "assigned_task_ids": assigned_task_ids,
        "module_deadlines": module_deadlines,
        "task_deadlines": task_deadlines,
    })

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

    results = _search_students_for_group(group, query)
    return JsonResponse({
        "results": [
            {
                "id": student.pk,
                "name": student.full_name or student.username,
                "username": student.username,
                "add_url": reverse("add_student_to_group", args=[group.pk]),
            }
            for student in results
        ]
    })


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
        student = User.objects.get(pk=int(user_id), is_teacher=False, is_teacher_coordinator=False, is_superuser=False, is_active=True)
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
        group=group, student=student, status=GroupInvitation.STATUS_PENDING,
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
        return JsonResponse({
            "ok": True,
            "created": created,
            "message": message,
            "student_name": student.full_name or student.username,
            "invited_at": timezone.localtime(invitation.created_at).strftime("%d.%m.%Y %H:%M"),
        })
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


# Сброс сохранённого кода: ученик очищает редактор и начинает задачу заново.
@login_required
@require_POST
def reset_code(request):
    try:
        data = json.loads(request.body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"error": "Некорректный JSON"}, status=400)
    task_id = data.get("task_id")
    if task_id is None:
        return JsonResponse({"error": "Не указана задача"}, status=400)
    task = get_object_or_404(visible_tasks_for_user(request.user), pk=task_id)
    UserProgress.objects.filter(user=request.user, task=task).update(code_solution="")
    return JsonResponse({"success": True})


# Дублирование материалов: копия создаётся у того же преподавателя, назначения и прогресс не копируются.
@login_required
@require_POST
def duplicate_task(request, task_id):
    denied = teacher_required(request)
    if denied:
        return denied
    task = owned_task_or_404(request, task_id)
    with transaction.atomic():
        cases = list(task.cases.all())
        questions = list(task.quiz_questions.all())
        task.pk = None
        task.title = f"{task.title} (копия)"
        task.order = task.module.tasks.count()
        task.save()
        TestCase.objects.bulk_create([
            TestCase(task=task, input_data=case.input_data, expected_value=case.expected_value,
                     visibility=case.visibility, points=case.points, order=case.order)
            for case in cases
        ])
        QuizQuestion.objects.bulk_create([
            QuizQuestion(task=task, text=q.text, options=q.options, correct_option=q.correct_option,
                         points=q.points, order=q.order)
            for q in questions
        ])
    messages.success(request, f'Задача «{task.title}» создана как копия.')
    return redirect("view_module", module_id=task.module_id)


@login_required
@require_POST
def duplicate_module(request, module_id):
    denied = teacher_required(request)
    if denied:
        return denied
    module = owned_module_or_404(request, module_id)
    with transaction.atomic():
        tasks = list(module.tasks.prefetch_related("cases", "quiz_questions"))
        module.pk = None
        module.title = f"{module.title} (копия)"
        module.order = (Module.objects.order_by("-order").values_list("order", flat=True).first() or 0) + 1
        module.save()
        for task in tasks:
            cases = list(task.cases.all())
            questions = list(task.quiz_questions.all())
            task.pk = None
            task.module = module
            task.save()
            TestCase.objects.bulk_create([
                TestCase(task=task, input_data=case.input_data, expected_value=case.expected_value,
                         visibility=case.visibility, points=case.points, order=case.order)
                for case in cases
            ])
            QuizQuestion.objects.bulk_create([
                QuizQuestion(task=task, text=q.text, options=q.options, correct_option=q.correct_option,
                             points=q.points, order=q.order)
                for q in questions
            ])
    messages.success(request, f'Модуль «{module.title}» скопирован вместе с задачами.')
    return redirect("view_module", module_id=module.id)


# Порядок задач в модуле: принимает JSON-список идентификаторов в новом порядке.
@login_required
@require_POST
def reorder_tasks(request, module_id):
    denied = teacher_required(request)
    if denied:
        return JsonResponse({"error": "Недостаточно прав."}, status=403)
    module = owned_module_or_404(request, module_id)
    try:
        data = json.loads(request.body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"error": "Некорректный JSON"}, status=400)
    ordered_ids = data.get("task_ids")
    if not isinstance(ordered_ids, list):
        return JsonResponse({"error": "Ожидается список task_ids."}, status=400)
    owned_ids = set(module.tasks.values_list("pk", flat=True))
    if set(ordered_ids) != owned_ids or len(ordered_ids) != len(owned_ids):
        return JsonResponse({"error": "Список задач не совпадает с задачами модуля."}, status=400)
    with transaction.atomic():
        for index, task_id in enumerate(ordered_ids):
            Task.objects.filter(pk=task_id, module=module).update(order=index)
    return JsonResponse({"success": True})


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
    tasks = list(_group_tasks(group))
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
            cells.append({
                "task": task,
                "done": done,
                "attempts": attempts,
                "comment": comments.get((task.pk, student.pk)),
            })
            completed_count += 1 if done else 0
            attempts_total += attempts
        if tasks and completed_count == 0 and attempts_total > 0:
            stuck_students.append(student)
        matrix.append({"student": student, "cells": cells, "completed": completed_count, "attempts": attempts_total})

    task_stats = []
    for task in tasks:
        attempted = [attempts_map.get((student.pk, task.pk), 0) for student in students]
        with_attempts = [value for value in attempted if value > 0]
        task_stats.append({
            "task": task,
            "avg_attempts": (sum(with_attempts) / len(with_attempts)) if with_attempts else 0,
            "solved": sum(1 for student in students if (student.pk, task.pk) in completed_map),
        })

    return render(request, "group_progress.html", {
        "group": group,
        "tasks": tasks,
        "matrix": matrix,
        "task_stats": task_stats,
        "stuck_students": stuck_students,
    })


# Комментарий преподавателя к задаче ученика; при сохранении ученику уходит письмо.
@login_required
@require_POST
def save_task_comment(request, group_id, task_id, student_id):
    denied = teacher_required(request)
    if denied:
        return denied
    group = get_object_or_404(StudyGroup, pk=group_id, teacher=request.user)
    task = get_object_or_404(_group_tasks(group), pk=task_id)
    student = get_object_or_404(group.students, pk=student_id, is_teacher=False)
    text = request.POST.get("text", "").strip()
    if not text or len(text) > 2000:
        messages.error(request, "Комментарий обязателен и должен быть короче 2000 символов.")
        return redirect("group_progress", group_id=group.pk)
    comment, created = TaskComment.objects.update_or_create(
        task=task, student=student,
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
