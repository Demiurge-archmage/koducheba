from django.core import mail
from django.test import TestCase
from django.urls import reverse

from learning.models import GroupInvitation, Module, StudyGroup, Task, User, UserProgress


class CoordinatorPanelAndSettingsTests(TestCase):
    def setUp(self):
        self.coordinator = User.objects.create_user(
            username="coord", password="safe-password-123", full_name="Coord", is_teacher_coordinator=True
        )
        self.teacher = User.objects.create_user(
            username="teacher", password="safe-password-123", full_name="Teacher", is_teacher=True
        )
        self.student = User.objects.create_user(username="student", password="safe-password-123", full_name="Student")

    def test_pagination_and_role_filter(self):
        for i in range(30):
            User.objects.create_user(username=f"user{i}", password="safe-password-123", full_name=f"User {i}")
        self.client.force_login(self.coordinator)
        page1 = self.client.get(reverse("coordinator_panel"))
        self.assertEqual(len(page1.context["managed_users"]), 25)
        page2 = self.client.get(reverse("coordinator_panel"), {"page": 2})
        self.assertGreater(len(page2.context["managed_users"]), 0)
        teachers = self.client.get(reverse("coordinator_panel"), {"role": "teacher"})
        names = [u.username for u in teachers.context["managed_users"]]
        self.assertIn("teacher", names)
        self.assertNotIn("student", names)

    def test_invalid_login_keeps_entered_values(self):
        self.client.force_login(self.coordinator)
        response = self.client.post(
            reverse("coordinator_panel"),
            {
                "user_id": self.student.pk,
                "action": "update_name",
                "full_name": "Новое Имя",
                "username": "не-почта",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Новое Имя")
        self.student.refresh_from_db()
        self.assertEqual(self.student.full_name, "Student")

    def test_invite_returns_json_without_redirect(self):
        group = StudyGroup.objects.create(name="G", teacher=self.teacher)
        self.client.force_login(self.teacher)
        response = self.client.post(
            reverse("add_student_to_group", args=[group.pk]),
            {"user_id": self.student.pk},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["ok"])
        self.assertTrue(data["created"])
        self.assertTrue(GroupInvitation.objects.filter(group=group, student=self.student).exists())

    def test_password_mismatch_rejected(self):
        self.student.email = "student@example.com"
        self.student.save(update_fields=["email"])
        self.client.force_login(self.student)
        response = self.client.post(
            reverse("profile_settings"),
            {
                "action": "send_code",
                "username": "student@example.com",
                "new_password": "brand-new-pass-1",
                "confirm_password": "другой-пароль",
            },
        )
        self.assertRedirects(response, reverse("profile_settings"))
        self.student.refresh_from_db()
        self.assertTrue(self.student.check_password("safe-password-123"))

    def test_revoke_other_devices_keeps_current(self):
        from datetime import timedelta

        from django.utils import timezone

        from learning.models import TrustedDevice
        from learning.views import _hash_secret

        other = TrustedDevice.objects.create(
            user=self.student, token_hash="b" * 64, expires_at=timezone.now() + timedelta(days=30)
        )
        current = TrustedDevice.objects.create(
            user=self.student, token_hash=_hash_secret("raw-token"), expires_at=timezone.now() + timedelta(days=30)
        )
        self.client.force_login(self.student)
        self.client.cookies["trusted_device"] = "raw-token"
        response = self.client.post(reverse("profile_settings"), {"action": "revoke_other_devices"})
        self.assertRedirects(response, f"{reverse('profile_settings')}?tab=devices")
        self.assertTrue(TrustedDevice.objects.filter(pk=current.pk).exists())
        self.assertFalse(TrustedDevice.objects.filter(pk=other.pk).exists())

    def test_profile_page_lists_trusted_devices(self):
        from datetime import timedelta

        from django.utils import timezone

        from learning.models import TrustedDevice

        TrustedDevice.objects.create(
            user=self.student, token_hash="c" * 64, label="Браузер", expires_at=timezone.now() + timedelta(days=30)
        )
        self.client.force_login(self.student)
        response = self.client.get(reverse("profile_settings"))
        self.assertContains(response, 'data-tab-panel="devices"')
        self.assertContains(response, "Браузер")


class PrivacyAndLimitsTests(TestCase):
    """Страницы ошибок, согласие на ПДн, удаление аккаунта, настройка писем, квоты."""

    def setUp(self):
        from django.core.cache import cache

        cache.clear()
        self.student = User.objects.create_user(
            username="st@example.com", password="safe-password-123", full_name="Student", email_verified=True
        )
        self.teacher = User.objects.create_user(
            username="tch@example.com", password="safe-password-123", full_name="Teacher", is_teacher=True
        )

    def test_custom_404_page(self):
        response = self.client.get("/definitely-not-a-page")
        self.assertEqual(response.status_code, 404)
        self.assertContains(response, "Страница не найдена", status_code=404)

    def test_registration_requires_personal_data_consent(self):
        response = self.client.post(
            reverse("register"),
            {
                "full_name": "New User",
                "email": "new@example.com",
                "password": "unique-password-42",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(User.objects.filter(username="new@example.com").exists())

        response = self.client.post(
            reverse("register"),
            {
                "full_name": "New User",
                "email": "new@example.com",
                "password": "unique-password-42",
                "personal_data_consent": "on",
            },
        )
        self.assertEqual(response.status_code, 302)
        user = User.objects.get(username="new@example.com")
        self.assertIsNotNone(user.personal_data_consent_at)

    def test_duplicate_registration_does_not_reveal_account_existence(self):
        response = self.client.post(
            reverse("register"),
            {
                "full_name": "Student",
                "email": "st@example.com",
                "password": "safe-password-123",
                "personal_data_consent": "on",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("login"))
        # Уведомление владельцу адреса ушло, но новый аккаунт не создан.
        self.assertEqual(User.objects.filter(username__iexact="st@example.com").count(), 1)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Попытка регистрации", mail.outbox[0].subject)

    def test_reregistration_of_unverified_account_resends_code(self):
        pending = User.objects.create_user(
            username="pending@example.com",
            email="pending@example.com",
            password="old-password-11",
            full_name="Pending",
            email_verified=False,
        )
        response = self.client.post(
            reverse("register"),
            {
                "full_name": "Pending Updated",
                "email": "pending@example.com",
                "password": "unique-password-42",
                "personal_data_consent": "on",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("verify_email_code"))
        self.assertEqual(User.objects.filter(username__iexact="pending@example.com").count(), 1)
        pending.refresh_from_db()
        self.assertEqual(pending.full_name, "Pending Updated")
        self.assertTrue(pending.check_password("unique-password-42"))
        self.assertIn("Код", mail.outbox[-1].body)

    def test_registration_code_can_be_confirmed_from_another_device(self):
        self.client.post(
            reverse("register"),
            {
                "full_name": "New User",
                "email": "new@example.com",
                "password": "unique-password-42",
                "personal_data_consent": "on",
            },
        )
        code = mail.outbox[-1].body.split("Код: ")[1][:6]
        # «Другое устройство»: новый клиент без сессии регистрации.
        other_device = self.client_class()
        response = other_device.get(reverse("verify_email_code"))
        self.assertContains(response, 'name="email"')
        response = other_device.post(
            reverse("verify_email_code"), {"email": "new@example.com", "code": code}
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("dashboard"))
        self.assertTrue(User.objects.get(username="new@example.com").email_verified)

    def test_register_is_rate_limited(self):
        for index in range(5):
            response = self.client.post(
                reverse("register"),
                {
                    "full_name": "User",
                    "email": f"spam{index}@example.com",
                    "password": "unique-password-42",
                    "personal_data_consent": "on",
                },
            )
            self.assertEqual(response.status_code, 302)
            self.assertEqual(response.url, reverse("verify_email_code"))
        # Шестая попытка с того же IP отклонена лимитом.
        response = self.client.post(
            reverse("register"),
            {
                "full_name": "User",
                "email": "spam5@example.com",
                "password": "unique-password-42",
                "personal_data_consent": "on",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("register"))
        self.assertFalse(User.objects.filter(username="spam5@example.com").exists())

    def test_email_code_sending_is_throttled_per_address(self):
        from django.core.cache import cache

        from learning.views.auth import EmailCodeThrottleError, _issue_session_email_code

        cache.clear()
        request = type("R", (), {"session": {}})()
        for _ in range(3):
            _issue_session_email_code(request, self.student, "profile", "Тема", "Введите код.")
        with self.assertRaises(EmailCodeThrottleError):
            _issue_session_email_code(request, self.student, "profile", "Тема", "Введите код.")

    def test_delete_account_with_wrong_password_rejected(self):
        self.client.force_login(self.student)
        response = self.client.post(reverse("profile_settings"), {"action": "delete_account", "password": "wrong"})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(User.objects.filter(pk=self.student.pk).exists())

    def test_teacher_with_content_cannot_delete_account(self):
        Module.objects.create(title="M", created_by=self.teacher)
        StudyGroup.objects.create(name="G", teacher=self.teacher)
        self.client.force_login(self.teacher)
        response = self.client.post(
            reverse("profile_settings"), {"action": "delete_account", "password": "safe-password-123"}
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(User.objects.filter(pk=self.teacher.pk).exists())

    def test_student_can_delete_account_and_progress_cascades(self):
        module = Module.objects.create(title="M", created_by=self.teacher)
        task = Task.objects.create(title="T", description="d", module=module)
        UserProgress.objects.create(user=self.student, task=task, code_solution="x")
        self.client.force_login(self.student)
        response = self.client.post(
            reverse("profile_settings"), {"action": "delete_account", "password": "safe-password-123"}
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(User.objects.filter(pk=self.student.pk).exists())
        self.assertEqual(UserProgress.objects.count(), 0)
        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.status_code, 302)

    def test_email_notification_preference_is_respected(self):
        from learning.emails import queue_user_email

        self.student.email_notifications = False
        self.student.save(update_fields=["email_notifications"])
        self.assertFalse(queue_user_email(self.student, "Тема", "Тело"))
        self.assertEqual(len(mail.outbox), 0)

        self.client.force_login(self.student)
        response = self.client.post(
            reverse("profile_settings"), {"action": "notification_settings", "email_notifications": "on"}
        )
        self.assertEqual(response.status_code, 302)
        self.student.refresh_from_db()
        self.assertTrue(self.student.email_notifications)
        self.assertTrue(queue_user_email(self.student, "Тема", "Тело"))
        self.assertEqual(len(mail.outbox), 1)

    def test_module_quota_blocks_creation(self):
        from unittest.mock import patch as mock_patch

        self.client.force_login(self.teacher)
        with mock_patch("learning.views.tasks.MAX_MODULES_PER_TEACHER", 0):
            response = self.client.post(reverse("create_module"), {"title": "Too many"})
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Module.objects.filter(created_by=self.teacher).exists())

    def test_task_quota_blocks_creation(self):
        from unittest.mock import patch as mock_patch

        module = Module.objects.create(title="M", created_by=self.teacher)
        self.client.force_login(self.teacher)
        with mock_patch("learning.views.tasks.MAX_TASKS_PER_MODULE", 0):
            response = self.client.post(
                reverse("add_task", args=[module.pk]),
                {"title": "T", "description": "d", "execution_mode": "program", "expected_output": "5"},
            )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Task.objects.filter(module=module).count(), 0)

    def test_group_quota_blocks_creation(self):
        from unittest.mock import patch as mock_patch

        self.client.force_login(self.teacher)
        with mock_patch("learning.views.groups.MAX_GROUPS_PER_TEACHER", 0):
            response = self.client.post(reverse("study_groups"), {"name": "New group"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(StudyGroup.objects.filter(teacher=self.teacher).count(), 0)
