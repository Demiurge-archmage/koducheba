import os
from unittest.mock import patch

from django.core import mail
from django.test import TestCase
from django.urls import reverse

from learning.models import Module, Submission, Task, User


class ProductionReadinessTests(TestCase):
    """Rate limiting чувствительных эндпоинтов и сброс зависших проверок."""

    def setUp(self):
        from django.core.cache import cache

        cache.clear()
        self.user = User.objects.create_user(
            username="victim@example.com", password="safe-password-123", full_name="Victim", email_verified=True
        )

    def test_login_rate_limit_blocks_after_ten_attempts(self):
        for _ in range(10):
            response = self.client.post(reverse("login"), {"email": "victim@example.com", "password": "wrong"})
            self.assertEqual(response.status_code, 302)
        response = self.client.post(reverse("login"), {"email": "victim@example.com", "password": "wrong"})
        self.assertEqual(response.status_code, 302)
        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.status_code, 302)

    def test_rate_limit_counts_per_ip(self):
        for _ in range(10):
            self.client.post(reverse("login"), {"email": "victim@example.com", "password": "wrong"})
        response = self.client.post(
            reverse("login"), {"email": "victim@example.com", "password": "wrong"}, REMOTE_ADDR="10.0.0.9"
        )
        self.assertEqual(response.status_code, 302)

    def test_fail_stale_submissions_marks_old_queued_as_failed(self):
        from datetime import timedelta

        from django.utils import timezone

        from learning.tasks import fail_stale_submissions

        teacher = User.objects.create_user(
            username="t@example.com", password="safe-password-123", full_name="T", is_teacher=True
        )
        module = Module.objects.create(title="M", created_by=teacher)
        task = Task.objects.create(title="T", description="d", module=module)
        stale = Submission.objects.create(user=self.user, task=task, code="x", status=Submission.STATUS_QUEUED)
        Submission.objects.filter(pk=stale.pk).update(created_at=timezone.now() - timedelta(minutes=30))
        fresh = Submission.objects.create(user=self.user, task=task, code="x", status=Submission.STATUS_QUEUED)

        updated = fail_stale_submissions()
        self.assertEqual(updated, 1)
        stale.refresh_from_db()
        self.assertEqual(stale.status, Submission.STATUS_FAILED)
        self.assertTrue(stale.error_message)
        fresh.refresh_from_db()
        self.assertEqual(fresh.status, Submission.STATUS_QUEUED)

    def test_email_queue_falls_back_to_sync_send_without_redis(self):
        from learning.emails import queue_user_email

        with patch.dict(os.environ, {"REDIS_URL": ""}):
            self.assertTrue(queue_user_email(self.user, "Тема", "Тело письма"))
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].subject, "Тема")
