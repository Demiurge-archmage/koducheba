"""Аутентификация: регистрация, вход, подтверждения по почте, доверенные устройства."""

import hashlib
import hmac
import logging
import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, login, logout, password_validation, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import Q
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from ..models import AuthEmailToken, TrustedDevice, User
from ..ratelimit import rate_limit

logger = logging.getLogger(__name__)

# Email authentication helpers
DEVICE_COOKIE = "trusted_device"
DEVICE_MAX_AGE = 60 * 60 * 24 * 30  # 30 days


def _hash_secret(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class EmailCodeThrottleError(Exception):
    """Превышен лимит отправок кода на один адрес."""


def _send_auth_email(user, subject, body):
    return send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [user.email], fail_silently=False)


def _new_auth_token(user, purpose, lifetime_minutes=30):
    raw = secrets.token_urlsafe(32)
    AuthEmailToken.objects.create(
        user=user,
        token_hash=_hash_secret(raw),
        purpose=purpose,
        expires_at=timezone.now() + timedelta(minutes=lifetime_minutes),
    )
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
    TrustedDevice.objects.create(
        user=user,
        token_hash=_hash_secret(raw),
        label="Браузер",
        expires_at=timezone.now() + timedelta(seconds=DEVICE_MAX_AGE),
    )
    response.set_cookie(
        DEVICE_COOKIE, raw, max_age=DEVICE_MAX_AGE, httponly=True, secure=not settings.DEBUG, samesite="Lax"
    )
    return response


def _issue_session_email_code(request, user, purpose, subject, intro, recipient=None):
    # Дроссель отправок на один адрес: без него формы с кодом (регистрация,
    # смена логина/пароля) можно использовать для бомбежки чужой почты.
    recipient_email = (recipient or user.email or "").lower()
    throttle_key = f"email-code:{purpose}:{recipient_email}"
    sent = cache.get(throttle_key, 0)
    if sent >= 3:
        raise EmailCodeThrottleError("Код уже отправлен. Подождите несколько минут перед повторной отправкой.")
    cache.set(throttle_key, sent + 1, 600)
    code = f"{secrets.randbelow(1_000_000):06d}"
    # Код хранится на сервере, а не в сессии браузера: подтвердить его можно
    # с любого устройства, зная почту и код из письма.
    cache.set(_code_store_key(purpose, recipient_email), {"hash": _hash_secret(code), "attempts": 0}, 600)
    send_mail(
        subject,
        f"{intro}\n\nКод: {code}\nКод действует 10 минут.",
        settings.DEFAULT_FROM_EMAIL,
        [recipient or user.email],
        fail_silently=False,
    )


def _code_store_key(purpose, email):
    return f"email-code-value:{purpose}:{(email or '').lower()}"


def _check_session_email_code(request, purpose, code, email):
    key = _code_store_key(purpose, email)
    stored = cache.get(key)
    if not stored or int(stored.get("attempts", 0)) >= 5:
        return False
    if not hmac.compare_digest(_hash_secret(code), stored["hash"]):
        stored["attempts"] = int(stored.get("attempts", 0)) + 1
        cache.set(key, stored, 600)
        return False
    cache.delete(key)
    return True


@rate_limit("register", limit=5, window_seconds=600)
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
    existing = User.objects.filter(Q(username__iexact=email) | Q(email__iexact=email)).first()
    if existing and existing.email_verified:
        # Не раскрываем, занят ли адрес: ответ одинаковый для любого подтверждённого адреса.
        # Владельцу отправляем уведомление — если это он, подскажет войти.
        try:
            send_mail(
                "Попытка регистрации на КодУчёбе",
                "Здравствуйте!\n\nКто-то (возможно, вы) указал этот адрес при регистрации на сайте КодУчёба."
                " Аккаунт с такой почтой уже существует. Если это были вы — войдите с прежним паролем."
                " Если нет — просто проигнорируйте это письмо.",
                settings.DEFAULT_FROM_EMAIL,
                [email],
                fail_silently=True,
            )
        except Exception:
            logger.exception("Не удалось отправить уведомление о повторной регистрации")
        messages.success(request, "Если этот адрес ещё не занят, мы отправили шестизначный код на вашу почту.")
        return redirect("login")
    candidate = User(username=email, email=email, full_name=full_name)
    try:
        password_validation.validate_password(password, user=candidate)
    except ValidationError as exc:
        for error in exc.messages:
            messages.error(request, error)
        return redirect("register")
    # Неподтверждённый аккаунт с этой почтой — незавершённая регистрация:
    # обновляем его данные и отправляем код заново, а не отказываем.
    created = existing is None
    user = existing
    try:
        if created:
            user = User.objects.create_user(
                username=email,
                email=email,
                password=password,
                full_name=full_name,
                is_teacher=False,
                email_verified=False,
                is_active=True,
                personal_data_consent_at=timezone.now(),
            )
        else:
            user.full_name = full_name
            user.set_password(password)
            user.personal_data_consent_at = timezone.now()
            user.save(update_fields=["full_name", "password", "personal_data_consent_at"])
        request.session["registration_user_id"] = user.pk
        _issue_session_email_code(
            request,
            user,
            "registration",
            "Код подтверждения регистрации",
            f"Здравствуйте, {user.full_name}! Введите код на сайте для подтверждения почты.",
        )
        messages.success(request, "Мы отправили шестизначный код на вашу почту.")
        return redirect("verify_email_code")
    except EmailCodeThrottleError as exc:
        logger.info("Дроссель кодов при регистрации: %s", exc)
        if created and user:
            user.delete()
        request.session.pop("registration_user_id", None)
        messages.error(request, str(exc))
        return redirect("register")
    except Exception:
        logger.exception("Не удалось отправить код подтверждения регистрации")
        if created and user:
            user.delete()
        request.session.pop("registration_user_id", None)
        messages.error(request, "Не удалось отправить код. Проверьте настройки почтового сервера и попробуйте снова.")
        return redirect("register")


@rate_limit("verify_email_code", limit=10, window_seconds=600)
def verify_email_code(request):
    user_id = request.session.get("registration_user_id")
    user = User.objects.filter(pk=user_id, email_verified=False).first() if user_id else None
    email = (request.POST.get("email") or request.GET.get("email") or "").strip().lower()
    if not user and email:
        # Подтверждение с другого устройства: сессии нет, ищем по почте.
        user = User.objects.filter(email__iexact=email, email_verified=False).first()
    if request.method == "POST":
        if not user:
            messages.error(request, "Аккаунт с такой почтой не найден или уже подтверждён. Зарегистрируйтесь.")
            return redirect("register")
        if not _check_session_email_code(request, "registration", request.POST.get("code", "").strip(), user.email):
            messages.error(request, "Код неверен, истёк или превышено число попыток.")
            return render(
                request,
                "verify_login.html",
                {"verification_title": "Подтверждение регистрации", "ask_email": not user_id, "email": user.email},
            )
        user.email_verified = True
        user.save(update_fields=["email_verified"])
        request.session.pop("registration_user_id", None)
        login(request, user, backend="django.contrib.auth.backends.ModelBackend")
        response = redirect("dashboard")
        _trust_current_device(response, user)
        messages.success(request, "Электронная почта подтверждена. Добро пожаловать!")
        return response
    if not user:
        # Сессии регистрации нет (например, письмо открыли на другом устройстве):
        # просим почту и код из письма вместо отказа.
        return render(
            request,
            "verify_login.html",
            {"verification_title": "Подтверждение регистрации", "ask_email": True, "email": email},
        )
    return render(
        request, "verify_login.html", {"verification_title": "Подтверждение регистрации", "email": user.email}
    )


def verify_email(request, token):
    token_row = (
        AuthEmailToken.objects.filter(
            token_hash=_hash_secret(token),
            purpose=AuthEmailToken.PURPOSE_VERIFY_EMAIL,
            consumed_at__isnull=True,
            expires_at__gt=timezone.now(),
        )
        .select_related("user")
        .first()
    )
    if not token_row:
        return render(
            request,
            "email_auth_result.html",
            {
                "title": "Ссылка недействительна",
                "message": "Ссылка уже использована или срок её действия истёк. Попробуйте зарегистрироваться ещё раз или запросить новое письмо.",
            },
            status=400,
        )
    with transaction.atomic():
        token_row = AuthEmailToken.objects.select_for_update().select_related("user").get(pk=token_row.pk)
        if token_row.consumed_at or token_row.expires_at <= timezone.now():
            return render(
                request,
                "email_auth_result.html",
                {"title": "Ссылка недействительна", "message": "Ссылка уже использована или срок её действия истёк."},
                status=400,
            )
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
        if next_url and url_has_allowed_host_and_scheme(
            next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
        ):
            response = redirect(next_url)
        else:
            response = redirect("dashboard")
        _trust_current_device(response, user)
        messages.success(request, f"Вход подтверждён. Добро пожаловать, {user.full_name}!")
        return response
    return render(request, "verify_login.html")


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
        if next_url and url_has_allowed_host_and_scheme(
            next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
        ):
            return redirect(next_url)
        return redirect("dashboard")
    code = f"{secrets.randbelow(1_000_000):06d}"
    challenge = AuthEmailToken.objects.create(
        user=user,
        token_hash=_hash_secret(secrets.token_urlsafe(32)),
        purpose=AuthEmailToken.PURPOSE_LOGIN,
        expires_at=timezone.now() + timedelta(minutes=10),
    )
    request.session["email_login_challenge"] = challenge.pk
    request.session["email_login_code_hash"] = _hash_secret(code)
    next_url = request.POST.get("next") or request.GET.get("next", "")
    request.session["email_login_next"] = (
        next_url
        if next_url
        and url_has_allowed_host_and_scheme(
            next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
        )
        else ""
    )
    request.session["email_login_attempts"] = 0
    try:
        _send_auth_email(
            user,
            "Код подтверждения входа",
            f"Код для входа: {code}\n\nКод действует 10 минут. Если вы не пытались войти, смените пароль.",
        )
    except Exception:
        logger.exception("Не удалось отправить код подтверждения входа")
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
            return redirect(f"{reverse('profile_settings')}?tab=notifications")
        if action == "delete_account":
            # Удаляем аккаунт по подтверждению паролем. Преподавателю сначала
            # нужно удалить свои группы и модули — иначе они пропадут у учеников
            # каскадно (StudyGroup.teacher и Module.created_by — CASCADE).
            password = request.POST.get("password", "")
            if not request.user.check_password(password):
                messages.error(request, "Неверный пароль. Аккаунт не удалён.")
                return redirect(f"{reverse('profile_settings')}?tab=danger")
            owned_groups = request.user.teaching_groups.count()
            owned_modules = request.user.created_modules.count()
            if owned_groups or owned_modules:
                messages.error(
                    request,
                    f"Нельзя удалить аккаунт: у вас есть {owned_groups} групп и {owned_modules} модулей. "
                    "Сначала удалите их (или попросите координатера снять права преподавателя).",
                )
                return redirect(f"{reverse('profile_settings')}?tab=danger")
            username = request.user.username
            request.user.delete()  # прогресс, отправки и устройства удаляются каскадно.
            logout(request)
            messages.success(
                request,
                f"Аккаунт {username} удалён. Данные останутся у преподавателей только в обезличенном виде статистики.",
            )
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
            if (
                username_changed
                and User.objects.exclude(pk=request.user.pk)
                .filter(Q(username__iexact=username) | Q(email__iexact=username))
                .exists()
            ):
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
                _issue_session_email_code(
                    request,
                    request.user,
                    "profile",
                    "Код изменения данных аккаунта",
                    "Подтвердите изменение логина или пароля кодом из письма.",
                )
            except EmailCodeThrottleError as exc:
                request.session.pop("profile_pending", None)
                messages.error(request, str(exc))
                return redirect("profile_settings")
            except Exception:
                request.session.pop("profile_pending", None)
                messages.error(request, "Не удалось отправить код на текущую почту.")
                return redirect("profile_settings")
            return render(request, "profile_settings.html", {"awaiting_code": True})
        if action in {"confirm", "confirm_new_email"}:
            purpose = "profile_new_email" if action == "confirm_new_email" else "profile"
            pending = request.session.get("profile_pending", {})
            code_email = (
                (pending.get("username") or request.user.email) if action == "confirm_new_email" else request.user.email
            )
            if not _check_session_email_code(request, purpose, request.POST.get("code", "").strip(), code_email):
                messages.error(request, "Код неверен, истёк или превышено число попыток.")
                return render(
                    request,
                    "profile_settings.html",
                    {"awaiting_code": True, "awaiting_new_email_code": action == "confirm_new_email"},
                )
            user = request.user
            username = pending.get("username") or user.username
            if action == "confirm" and username != user.email:
                try:
                    _issue_session_email_code(
                        request,
                        user,
                        "profile_new_email",
                        "Подтвердите новый адрес",
                        "Введите код для подтверждения нового адреса.",
                        recipient=username,
                    )
                except EmailCodeThrottleError as exc:
                    messages.error(request, str(exc))
                    return render(request, "profile_settings.html", {"awaiting_code": True})
                except Exception:
                    messages.error(request, "Не удалось отправить код на новый адрес.")
                    return render(request, "profile_settings.html", {"awaiting_code": True})
                return render(
                    request, "profile_settings.html", {"awaiting_code": True, "awaiting_new_email_code": True}
                )
            if (
                User.objects.exclude(pk=user.pk)
                .filter(Q(username__iexact=username) | Q(email__iexact=username))
                .exists()
            ):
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
                    # Письмо об изменении пароля — best-effort: аккаунт уже
                    # обновлён, не прерываем сценарий из-за сбоя SMTP.
                    logger.exception("Не удалось отправить письмо об изменении пароля на %s", old_email)
            messages.success(request, "Данные аккаунта обновлены.")
            return redirect("profile_settings")
        if action == "revoke_device":
            TrustedDevice.objects.filter(user=request.user, pk=request.POST.get("device_id", "")).delete()
            messages.success(request, "Устройство удалено из доверенных.")
            return redirect(f"{reverse('profile_settings')}?tab=devices")
        if action == "revoke_other_devices":
            raw = request.COOKIES.get(DEVICE_COOKIE, "")
            others = TrustedDevice.objects.filter(user=request.user)
            if raw:
                others = others.exclude(token_hash=_hash_secret(raw))
            deleted, _ = others.delete()
            messages.success(request, f"Доверенные устройства отозваны: {deleted}. Это устройство остаётся доверенным.")
            return redirect(f"{reverse('profile_settings')}?tab=devices")
    raw = request.COOKIES.get(DEVICE_COOKIE, "")
    devices = TrustedDevice.objects.filter(user=request.user, expires_at__gt=timezone.now()).order_by("-last_used_at")
    return render(
        request,
        "profile_settings.html",
        {
            "trusted_devices": devices,
            "current_device_hash": _hash_secret(raw) if raw else "",
        },
    )


# Выход
@login_required
@require_POST
def logout_view(request):
    logout(request)
    messages.info(request, "Вы вышли из системы")
    return redirect("index")
