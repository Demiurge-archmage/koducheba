"""Отправка информационных писем пользователям.

В отличие от кодов входа, эти письма не блокируют действие пользователя:
любые ошибки SMTP глушатся, чтобы не ломать основной сценарий.
"""

from django.conf import settings
from django.core.mail import send_mail


def send_user_email(user, subject, body):
    """Отправляет письмо адресу пользователя; возвращает True при успехе."""
    recipient = getattr(user, "email", "") or getattr(user, "username", "")
    if not recipient or "@" not in recipient:
        return False
    try:
        return bool(send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [recipient], fail_silently=True))
    except Exception:
        return False
