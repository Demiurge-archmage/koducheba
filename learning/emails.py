"""Отправка информационных писем пользователям.

Информационные письма (уведомления о назначениях, приглашениях, комментариях
и дедлайнах) не блокируют действие пользователя: любые ошибки SMTP глушатся.
При настроенном брокере (REDIS_URL) письма уходят через Celery-воркер,
иначе — синхронно, чтобы локальная разработка работала без Redis.

Коды входа и подтверждения аккаунта отправляются отдельно и синхронно —
см. ``learning.views.auth._send_auth_email``: их доставка критична для сценария.
"""

import os

from celery import shared_task
from django.conf import settings
from django.core.mail import send_mail


def _recipient(user):
    recipient = getattr(user, "email", "") or getattr(user, "username", "")
    return recipient if recipient and "@" in recipient else None


def send_user_email(user, subject, body):
    """Отправляет письмо адресу пользователя синхронно; возвращает True при успехе."""
    recipient = _recipient(user)
    if not recipient:
        return False
    try:
        return bool(send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [recipient], fail_silently=True))
    except Exception:
        return False


@shared_task(bind=True, name="learning.emails.send_user_email_task", max_retries=2, default_retry_delay=30)
def send_user_email_task(self, subject, body, recipient):
    """Отправка информационного письма воркером; повторяет при сбоях SMTP."""
    try:
        send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [recipient], fail_silently=False)
    except Exception as exc:
        raise self.retry(exc=exc) from exc


def queue_user_email(user, subject, body):
    """Ставит письмо в очередь Celery при наличии брокера, иначе шлёт синхронно.

    Уважает настройку пользователя: при отключенных информационных письмах
    письмо не отправляется (коды входа этой настройкой не затрагиваются).
    """
    if getattr(user, "email_notifications", True) is False:
        return False
    recipient = _recipient(user)
    if not recipient:
        return False
    if os.environ.get("REDIS_URL"):
        send_user_email_task.delay(subject, body, recipient)
        return True
    return send_user_email(user, subject, body)
