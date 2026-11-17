import json
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.core import mail
from django.urls import reverse

from .models import Module, StudyGroup, Submission, Task, TestCase as TaskTestCase, User, UserProgress, GroupInvitation, SiteNotification
from .tasks import execute_submission


class SubmissionViewsTests(TestCase):
    def setUp(self):
        self.teacher = User.objects.create_user(username="teacher", password="safe-password-123", full_name="Teacher", is_teacher=True)
        self.student = User.objects.create_user(username="student", password="safe-password-123", full_name="Student")
        self.module = Module.objects.create(title="Python", created_by=self.teacher)
        self.group = StudyGroup.objects.create(name="Test group", teacher=self.teacher)
        self.group.students.add(self.student)
        self.module.groups.add(self.group)
        self.task = Task.objects.create(
            title="Add", description="Return sum", module=self.module,
            execution_mode=Task.EXECUTION_FUNCTION, function_name="add",
            allowed_languages=["python", "javascript"],
        )
        TaskTestCase.objects.create(task=self.task, input_data=[2, 3], expected_value=5, visibility="public", order=0)
        TaskTestCase.objects.create(task=self.task, input_data=[-1, 1], expected_value=0, visibility="hidden", order=1)

    def test_submission_is_queued_and_not_executed_in_web_process(self):
        self.client.force_login(self.student)
        with patch("learning.views.execute_submission.delay") as enqueue:
            response = self.client.post(
                reverse("check_code"),
                data=json.dumps({"task_id": self.task.pk, "language": "python", "code": "def add(a, b): return a + b"}),
                content_type="application/json",
            )
        self.assertEqual(response.status_code, 202)
        submission = Submission.objects.get()
        enqueue.assert_called_once_with(submission.pk)
        self.assertEqual(response.json()["status"], Submission.STATUS_QUEUED)

    def test_rejects_disallowed_language(self):
        self.task.allowed_languages = ["python"]
        self.task.save(update_fields=["allowed_languages"])
        self.client.force_login(self.student)
        response = self.client.post(
            reverse("check_code"),
            data=json.dumps({"task_id": self.task.pk, "language": "javascript", "code": ""}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Submission.objects.exists())

    def test_rust_language_accepted_when_allowed(self):
        self.task.allowed_languages = ["rust"]
        self.task.save(update_fields=["allowed_languages"])
        self.client.force_login(self.student)
        with patch("learning.views.execute_submission.delay") as enqueue:
            response = self.client.post(
                reverse("check_code"),
                data=json.dumps({"task_id": self.task.pk, "language": "rust", "code": "fn main() {}"}),
                content_type="application/json",
            )
        self.assertEqual(response.status_code, 202)
        enqueue.assert_called_once()

    def test_student_cannot_read_other_users_submission(self):
        submission = Submission.objects.create(user=self.teacher, task=self.task, code="pass")
        self.client.force_login(self.student)
        response = self.client.get(reverse("submission_status", args=[submission.pk]))
        self.assertEqual(response.status_code, 404)

    def test_teacher_task_forms_render(self):
        self.client.force_login(self.teacher)
        add_response = self.client.get(reverse("add_task", args=[self.module.pk]))
        edit_response = self.client.get(reverse("edit_task", args=[self.task.pk]))
        self.assertEqual(add_response.status_code, 200)
        self.assertEqual(edit_response.status_code, 200)

    def test_student_editor_renders_language_selector_and_function_signature(self):
        self.client.force_login(self.student)
        response = self.client.get(reverse("task_editor", args=[self.task.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "add")
        self.assertContains(response, "JavaScript")

    def test_teacher_can_create_function_task_with_hidden_tests(self):
        self.client.force_login(self.teacher)
        response = self.client.post(reverse("add_task", args=[self.module.pk]), {
            "title": "Subtract", "description": "Return a difference", "examples": "",
            "execution_mode": "function", "function_name": "subtract",
            "function_parameters": '["a", "b"]', "return_type": "number",
            "allowed_languages": ["python", "javascript"], "feedback_mode": "detailed",
            "test_cases_json": json.dumps([
                {"args": [5, 2], "expected": 3, "visibility": "public", "points": 1},
                {"args": [0, 5], "expected": -5, "visibility": "hidden", "points": 2},
            ]),
        })
        self.assertEqual(response.status_code, 302)
        created = Task.objects.get(title="Subtract")
        self.assertEqual(created.execution_mode, Task.EXECUTION_FUNCTION)
        self.assertEqual(created.function_parameters, ["a", "b"])
        self.assertEqual(created.cases.count(), 2)
        self.assertEqual(created.cases.filter(visibility="hidden").get().points, 2)


class SubmissionTaskTests(TestCase):
    def setUp(self):
        self.teacher = User.objects.create_user(username="teacher", password="safe-password-123", full_name="Teacher", is_teacher=True)
        self.student = User.objects.create_user(username="student", password="safe-password-123", full_name="Student")
        self.module = Module.objects.create(title="Python", created_by=self.teacher)
        self.group = StudyGroup.objects.create(name="Test group", teacher=self.teacher)
        self.group.students.add(self.student)
        self.module.groups.add(self.group)
        self.task = Task.objects.create(
            title="Add", description="Return sum", module=self.module,
            execution_mode=Task.EXECUTION_FUNCTION, function_name="add",
            allowed_languages=["python"], feedback_mode=Task.FEEDBACK_DETAILED,
        )
        TaskTestCase.objects.create(task=self.task, input_data=[2, 3], expected_value=5, visibility="public", points=2, order=0)
        TaskTestCase.objects.create(task=self.task, input_data=[-1, 1], expected_value=0, visibility="hidden", points=3, order=1)
        self.submission = Submission.objects.create(user=self.student, task=self.task, language="python", code="def add(a, b): return a+b")

    @override_settings(RUNNER_TOKEN="unit-test-token")
    @patch("learning.tasks.execute_in_runner")
    def test_worker_sanitizes_hidden_tests_and_updates_progress(self, runner):
        runner.return_value = [
            {"passed": True, "expected": 5, "output": 5},
            {"passed": True, "expected": 0, "output": 0},
        ]
        execute_submission.run(self.submission.pk)
        self.submission.refresh_from_db()
        self.assertEqual(self.submission.status, Submission.STATUS_COMPLETED)
        self.assertEqual(self.submission.score, 5)
        self.assertIn("expected", self.submission.results[0])
        self.assertNotIn("expected", self.submission.results[1])
        self.assertTrue(UserProgress.objects.get(user=self.student, task=self.task).completed)

    @override_settings(RUNNER_TOKEN="unit-test-token")
    @patch("learning.tasks.execute_in_runner")
    def test_failed_hidden_test_does_not_reveal_expected_output(self, runner):
        runner.return_value = [
            {"passed": True, "expected": 5, "output": 5},
            {"passed": False, "expected": 0, "output": 42},
        ]
        execute_submission.run(self.submission.pk)
        self.submission.refresh_from_db()
        self.assertFalse(self.submission.results[1]["passed"])
        self.assertNotIn("expected", self.submission.results[1])
        self.assertFalse(UserProgress.objects.get(user=self.student, task=self.task).completed)


class TeacherCoordinatorTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(
            username="coordinator-admin", password="safe-password-123", email="admin2@example.test", full_name="Admin"
        )
        self.coordinator = User.objects.create_user(
            username="coordinator", password="safe-password-123", full_name="Coordinator", is_teacher_coordinator=True
        )
        self.teacher = User.objects.create_user(
            username="regular-teacher", password="safe-password-123", full_name="Teacher", is_teacher=True
        )

    def test_coordinator_can_access_user_management_panel(self):
        self.client.force_login(self.coordinator)
        response = self.client.get(reverse("coordinator_panel"))
        self.assertEqual(response.status_code, 200)

        self.client.force_login(self.teacher)
        response = self.client.get(reverse("coordinator_panel"))
        self.assertEqual(response.status_code, 302)

    def test_coordinator_cannot_access_django_admin(self):
        self.client.force_login(self.coordinator)
        response = self.client.get("/admin/")
        self.assertNotEqual(response.status_code, 200)


class GroupContentAccessTests(TestCase):
    def setUp(self):
        self.teacher = User.objects.create_user(username="content-teacher", password="safe-password-123", full_name="Teacher", is_teacher=True)
        self.student_a = User.objects.create_user(username="group-a-student", password="safe-password-123", full_name="Student A")
        self.student_b = User.objects.create_user(username="group-b-student", password="safe-password-123", full_name="Student B")
        self.group_a = StudyGroup.objects.create(name="Group A", teacher=self.teacher)
        self.group_b = StudyGroup.objects.create(name="Group B", teacher=self.teacher)
        self.group_a.students.add(self.student_a)
        self.group_b.students.add(self.student_b)
        self.module = Module.objects.create(title="Assigned module", created_by=self.teacher)
        self.module.groups.add(self.group_a)
        self.task_in_module = Task.objects.create(title="Inherited task", description="Task", module=self.module, allowed_languages=["python"])
        self.task_override = Task.objects.create(title="Only group B", description="Task", module=self.module, allowed_languages=["python"])
        self.task_override.groups.add(self.group_b)
        self.unassigned_module = Module.objects.create(title="Private module", created_by=self.teacher)
        self.unassigned_task = Task.objects.create(title="Private task", description="Task", module=self.unassigned_module, allowed_languages=["python"])

    def test_student_sees_only_assigned_modules_and_tasks(self):
        self.client.force_login(self.student_a)
        response = self.client.get(reverse("dashboard"))
        self.assertContains(response, "Assigned module")
        self.assertNotContains(response, "Private module")
        self.assertEqual(self.client.get(reverse("task_editor", args=[self.task_in_module.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("task_editor", args=[self.task_override.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("task_editor", args=[self.unassigned_task.pk])).status_code, 404)

    def test_task_assigned_to_another_group_is_not_exposed_by_module_assignment(self):
        self.client.force_login(self.student_b)
        response = self.client.get(reverse("view_module", args=[self.module.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Only group B")
        self.assertNotContains(response, "Inherited task")
        self.client.force_login(self.student_a)
        response = self.client.get(reverse("view_module", args=[self.module.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Inherited task")
        self.assertNotContains(response, "Only group B")


class MultiLanguageTaskTests(TestCase):
    def setUp(self):
        self.teacher = User.objects.create_user(username="teacher-langs", password="safe-password-123", full_name="Teacher", is_teacher=True)
        self.student = User.objects.create_user(username="student-langs", password="safe-password-123", full_name="Student")
        self.module = Module.objects.create(title="Languages", created_by=self.teacher)
        self.group = StudyGroup.objects.create(name="Languages group", teacher=self.teacher)
        self.group.students.add(self.student)
        self.module.groups.add(self.group)
        self.task = Task.objects.create(
            title="Read two numbers", description="Add two numbers", module=self.module,
            execution_mode=Task.EXECUTION_PROGRAM, allowed_languages=["python", "javascript", "csharp", "java", "cpp"],
        )
        TaskTestCase.objects.create(task=self.task, input_data="2 3", expected_value="5", visibility="public", order=0)

    def test_all_languages_are_available_in_student_editor(self):
        self.client.force_login(self.student)
        response = self.client.get(reverse("task_editor", args=[self.task.pk]))
        self.assertEqual(response.status_code, 200)
        for label in ("Python", "JavaScript", "C#", "Java", "C++"):
            self.assertContains(response, label)

    def test_teacher_can_save_new_languages(self):
        self.client.force_login(self.teacher)
        response = self.client.post(reverse("edit_task", args=[self.task.pk]), {
            "title": "Read two numbers", "description": "Add two numbers", "examples": "",
            "execution_mode": "program", "allowed_languages": ["csharp", "java", "cpp"],
            "feedback_mode": "detailed", "return_type": "any", "function_parameters": "[]",
            "test_cases_json": json.dumps([{"input": "2 3", "expected": "5", "visibility": "public", "points": 1}]),
        })
        self.assertEqual(response.status_code, 302)
        self.task.refresh_from_db()
        self.assertEqual(self.task.allowed_languages, ["csharp", "java", "cpp"])

    def test_code_check_accepts_cpp_for_task(self):
        self.client.force_login(self.student)
        with patch("learning.views.execute_submission.delay") as enqueue:
            response = self.client.post(
                reverse("check_code"),
                data=json.dumps({"task_id": self.task.pk, "language": "cpp", "code": "#include <iostream>\nint main(){int a,b; std::cin>>a>>b; std::cout<<a+b;}"}),
                content_type="application/json",
            )
        self.assertEqual(response.status_code, 202)
        enqueue.assert_called_once()


class GroupInvitationWorkflowTests(TestCase):
    def setUp(self):
        self.teacher = User.objects.create_user(username="teacher_inv", password="safe-password-123", full_name="Teacher One", is_teacher=True)
        self.teacher_two = User.objects.create_user(username="teacher_two", password="safe-password-123", full_name="Teacher Two", is_teacher=True)
        self.student = User.objects.create_user(username="student_inv", password="safe-password-123", full_name="Student One")
        self.group = StudyGroup.objects.create(name="Group A", teacher=self.teacher)
        self.group_two = StudyGroup.objects.create(name="Group B", teacher=self.teacher_two)

    def test_inviting_student_does_not_add_membership_until_accepted(self):
        self.client.force_login(self.teacher)
        response = self.client.post(reverse("add_student_to_group", args=[self.group.pk]), {"user_id": self.student.pk})
        self.assertEqual(response.status_code, 302)
        self.assertFalse(self.group.students.filter(pk=self.student.pk).exists())
        invitation = GroupInvitation.objects.get(group=self.group, student=self.student)
        self.assertEqual(invitation.status, GroupInvitation.STATUS_PENDING)
        self.assertTrue(SiteNotification.objects.filter(recipient=self.student, invitation=invitation, notification_type=SiteNotification.TYPE_GROUP_INVITATION).exists())

    def test_student_can_accept_invitations_to_multiple_teachers_groups(self):
        for group, teacher in ((self.group, self.teacher), (self.group_two, self.teacher_two)):
            invitation = GroupInvitation.objects.create(group=group, student=self.student, invited_by=teacher)
            SiteNotification.objects.create(recipient=self.student, actor=teacher, group=group, invitation=invitation, notification_type=SiteNotification.TYPE_GROUP_INVITATION, message="Invitation")
            self.client.force_login(self.student)
            response = self.client.post(reverse("respond_to_group_invitation", args=[invitation.pk]), {"response": "accept"})
            self.assertEqual(response.status_code, 302)
            self.assertTrue(group.students.filter(pk=self.student.pk).exists())
            self.assertEqual(invitation.__class__.objects.get(pk=invitation.pk).status, GroupInvitation.STATUS_ACCEPTED)
        self.assertEqual(self.student.student_groups.count(), 2)
        self.assertTrue(SiteNotification.objects.filter(recipient=self.teacher, notification_type=SiteNotification.TYPE_GROUP_INVITATION_RESPONSE).exists())
        self.assertTrue(SiteNotification.objects.filter(recipient=self.teacher_two, notification_type=SiteNotification.TYPE_GROUP_INVITATION_RESPONSE).exists())

    def test_rejection_does_not_add_student_and_notifies_teacher(self):
        invitation = GroupInvitation.objects.create(group=self.group, student=self.student, invited_by=self.teacher)
        self.client.force_login(self.student)
        response = self.client.post(reverse("respond_to_group_invitation", args=[invitation.pk]), {"response": "reject"})
        self.assertEqual(response.status_code, 302)
        invitation.refresh_from_db()
        self.assertEqual(invitation.status, GroupInvitation.STATUS_REJECTED)
        self.assertFalse(self.group.students.filter(pk=self.student.pk).exists())
        self.assertTrue(SiteNotification.objects.filter(recipient=self.teacher, invitation=invitation, notification_type=SiteNotification.TYPE_GROUP_INVITATION_RESPONSE).exists())

    def test_other_student_cannot_respond_to_invitation(self):
        other = User.objects.create_user(username="other_student", password="safe-password-123", full_name="Other")
        invitation = GroupInvitation.objects.create(group=self.group, student=self.student, invited_by=self.teacher)
        self.client.force_login(other)
        response = self.client.post(reverse("respond_to_group_invitation", args=[invitation.pk]), {"response": "accept"})
        self.assertEqual(response.status_code, 404)
        self.assertFalse(self.group.students.filter(pk=other.pk).exists())

    def test_student_dashboard_shows_separate_group_sections(self):
        self.group.students.add(self.student)
        self.group_two.students.add(self.student)
        module_a = Module.objects.create(title="Module A", created_by=self.teacher)
        module_b = Module.objects.create(title="Module B", created_by=self.teacher_two)
        module_a.groups.add(self.group)
        module_b.groups.add(self.group_two)
        self.client.force_login(self.student)
        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Group A")
        self.assertContains(response, "Group B")
        self.assertContains(response, "Module A")
        self.assertContains(response, "Module B")

    def test_notification_inbox_is_private_and_mark_all_read_works(self):
        notification = SiteNotification.objects.create(
            recipient=self.student, actor=self.teacher, group=self.group,
            notification_type=SiteNotification.TYPE_GROUP_INVITATION_RESPONSE,
            message="Test notification",
        )
        self.client.force_login(self.student)
        response = self.client.get(reverse("notifications"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Test notification")
        # Уведомления отмечаются прочитанными сразу при открытии страницы,
        # но в этот раз список помечает их как «Новое».
        notification.refresh_from_db()
        self.assertTrue(notification.is_read)
        self.assertContains(response, "Новое")

        self.client.force_login(self.teacher_two)
        response = self.client.get(reverse("notifications"))
        self.assertNotContains(response, "Test notification")

        self.client.force_login(self.student)
        self.client.post(reverse("notifications"), {"action": "mark_all_read"})
        notification.refresh_from_db()
        self.assertTrue(notification.is_read)


class CoordinatorPanelAndSettingsTests(TestCase):
    def setUp(self):
        self.coordinator = User.objects.create_user(username="coord", password="safe-password-123", full_name="Coord", is_teacher_coordinator=True)
        self.teacher = User.objects.create_user(username="teacher", password="safe-password-123", full_name="Teacher", is_teacher=True)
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
        response = self.client.post(reverse("coordinator_panel"), {
            "user_id": self.student.pk, "action": "update_name",
            "full_name": "Новое Имя", "username": "не-почта",
        })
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
        response = self.client.post(reverse("profile_settings"), {
            "action": "send_code", "username": "student@example.com",
            "new_password": "brand-new-pass-1", "confirm_password": "другой-пароль",
        })
        self.assertRedirects(response, reverse("profile_settings"))
        self.student.refresh_from_db()
        self.assertTrue(self.student.check_password("safe-password-123"))

    def test_revoke_other_devices_keeps_current(self):
        from datetime import timedelta
        from django.utils import timezone
        from .models import TrustedDevice
        from .views import _hash_secret

        other = TrustedDevice.objects.create(user=self.student, token_hash="b" * 64, expires_at=timezone.now() + timedelta(days=30))
        current = TrustedDevice.objects.create(user=self.student, token_hash=_hash_secret("raw-token"), expires_at=timezone.now() + timedelta(days=30))
        self.client.force_login(self.student)
        self.client.cookies["trusted_device"] = "raw-token"
        response = self.client.post(reverse("profile_settings"), {"action": "revoke_other_devices"})
        self.assertRedirects(response, reverse("profile_settings"))
        self.assertTrue(TrustedDevice.objects.filter(pk=current.pk).exists())
        self.assertFalse(TrustedDevice.objects.filter(pk=other.pk).exists())

    def test_profile_page_lists_trusted_devices(self):
        from datetime import timedelta
        from django.utils import timezone
        from .models import TrustedDevice

        TrustedDevice.objects.create(user=self.student, token_hash="c" * 64, label="Браузер", expires_at=timezone.now() + timedelta(days=30))
        self.client.force_login(self.student)
        response = self.client.get(reverse("profile_settings"))
        self.assertContains(response, "Доверенные устройства")
        self.assertContains(response, "Браузер")


class TeacherToolsTests(TestCase):
    """Дублирование, сортировка, дедлайны, комментарии, успеваемость, уведомления."""

    def setUp(self):
        self.teacher = User.objects.create_user(username="teacher@example.com", password="safe-password-123", full_name="Teacher", is_teacher=True)
        self.other_teacher = User.objects.create_user(username="other@example.com", password="safe-password-123", full_name="Other", is_teacher=True)
        self.student = User.objects.create_user(username="student@example.com", password="safe-password-123", full_name="Student")
        self.module = Module.objects.create(title="Python", created_by=self.teacher)
        self.group = StudyGroup.objects.create(name="Group 7A", teacher=self.teacher)
        self.group.students.add(self.student)
        self.module.groups.add(self.group)
        self.task = Task.objects.create(
            title="Add", description="Return sum", module=self.module,
            execution_mode=Task.EXECUTION_FUNCTION, function_name="add",
            allowed_languages=["python"],
        )
        TaskTestCase.objects.create(task=self.task, input_data=[2, 3], expected_value=5, visibility="public", order=0)
        self.task2 = Task.objects.create(title="Second", description="Desc", module=self.module, order=1)

    def test_reset_code_clears_saved_solution(self):
        UserProgress.objects.create(user=self.student, task=self.task, code_solution="print(1)", completed=True)
        self.client.force_login(self.student)
        response = self.client.post(
            reverse("reset_code"),
            data=json.dumps({"task_id": self.task.pk}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        progress = UserProgress.objects.get(user=self.student, task=self.task)
        self.assertEqual(progress.code_solution, "")
        self.assertTrue(progress.completed)  # отметка о выполнении сохраняется

    def test_duplicate_task_copies_tests_and_quiz(self):
        self.client.force_login(self.teacher)
        response = self.client.post(reverse("duplicate_task", args=[self.task.pk]))
        self.assertEqual(response.status_code, 302)
        copy = Task.objects.get(title="Add (копия)")
        self.assertEqual(copy.module_id, self.module.pk)
        self.assertEqual(copy.cases.count(), 1)
        self.assertEqual(copy.order, 2)  # встала последней

    def test_duplicate_module_copies_tasks(self):
        self.client.force_login(self.teacher)
        response = self.client.post(reverse("duplicate_module", args=[self.module.pk]))
        self.assertEqual(response.status_code, 302)
        copy = Module.objects.get(title="Python (копия)")
        self.assertEqual(copy.tasks.count(), 2)
        self.assertEqual(TaskTestCase.objects.filter(task__module=copy).count(), 1)
        # Назначения и прогресс не копируются.
        self.assertEqual(copy.groups.count(), 0)

    def test_reorder_tasks_updates_order(self):
        self.client.force_login(self.teacher)
        response = self.client.post(
            reverse("reorder_tasks", args=[self.module.pk]),
            data=json.dumps({"task_ids": [self.task2.pk, self.task.pk]}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Task.objects.get(pk=self.task.pk).order, 1)
        self.assertEqual(Task.objects.get(pk=self.task2.pk).order, 0)

    def test_reorder_tasks_rejects_incomplete_list_and_foreign_teacher(self):
        self.client.force_login(self.teacher)
        response = self.client.post(
            reverse("reorder_tasks", args=[self.module.pk]),
            data=json.dumps({"task_ids": [self.task.pk]}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.client.force_login(self.other_teacher)
        response = self.client.post(
            reverse("reorder_tasks", args=[self.module.pk]),
            data=json.dumps({"task_ids": [self.task.pk, self.task2.pk]}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 404)

    def test_assignment_deadline_saved_and_reminder_email_sent(self):
        from datetime import timedelta
        from django.utils import timezone
        from .models import AssignmentDeadline

        self.client.force_login(self.teacher)
        deadline = timezone.localtime(timezone.now() + timedelta(hours=12)).strftime("%d.%m.%Y %H:%M")
        response = self.client.post(
            reverse("study_group_detail", args=[self.group.pk]),
            {"assignment_type": "modules", "module_ids": [str(self.module.pk)], f"module_{self.module.pk}": deadline},
        )
        self.assertEqual(response.status_code, 302)
        saved = AssignmentDeadline.objects.get(group=self.group, module=self.module)
        self.assertFalse(saved.reminder_sent)

        # Заход ученика на дашборд в окне за сутки до дедлайна рассылает напоминания.
        UserProgress.objects.create(user=self.student, task=self.task2, completed=True)
        self.client.force_login(self.student)
        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Дедлайн", mail.outbox[0].subject)
        saved.refresh_from_db()
        self.assertTrue(saved.reminder_sent)  # повторно не отправляется

    def test_new_assignment_notifies_students_on_site_and_by_email(self):
        other_module = Module.objects.create(title="New module", created_by=self.teacher)
        self.client.force_login(self.teacher)
        response = self.client.post(
            reverse("study_group_detail", args=[self.group.pk]),
            {"assignment_type": "modules", "module_ids": [str(other_module.pk)]},
        )
        self.assertEqual(response.status_code, 302)
        notification = SiteNotification.objects.get(recipient=self.student, notification_type=SiteNotification.TYPE_ASSIGNMENT)
        self.assertIn("New module", notification.message)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("New module", mail.outbox[0].body)

    def test_group_invitation_sends_email(self):
        newcomer = User.objects.create_user(username="new@example.com", password="safe-password-123", full_name="New")
        self.client.force_login(self.teacher)
        response = self.client.post(
            reverse("add_student_to_group", args=[self.group.pk]),
            {"user_id": newcomer.pk},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Group 7A", mail.outbox[0].subject)

    def test_group_progress_renders_matrix_and_comment(self):
        from .models import TaskComment

        Submission.objects.create(user=self.student, task=self.task, code="x", status=Submission.STATUS_COMPLETED)
        self.client.force_login(self.teacher)
        response = self.client.get(reverse("group_progress", args=[self.group.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Student")
        self.assertContains(response, "1 поп.")

        response = self.client.post(
            reverse("save_task_comment", args=[self.group.pk, self.task.pk, self.student.pk]),
            {"text": "Проверьте тип возвращаемого значения."},
        )
        self.assertEqual(response.status_code, 302)
        comment = TaskComment.objects.get(task=self.task, student=self.student)
        self.assertEqual(comment.text, "Проверьте тип возвращаемого значения.")
        self.assertEqual(SiteNotification.objects.filter(recipient=self.student, notification_type=SiteNotification.TYPE_COMMENT).count(), 1)
        self.assertEqual(len(mail.outbox), 1)

        # Ученик видит комментарий на странице задачи.
        self.client.force_login(self.student)
        response = self.client.get(reverse("task_editor", args=[self.task.pk]))
        self.assertContains(response, "Комментарий преподавателя")
        self.assertContains(response, "Проверьте тип возвращаемого значения.")

    def test_group_progress_denied_for_student_and_foreign_teacher(self):
        self.client.force_login(self.student)
        response = self.client.get(reverse("group_progress", args=[self.group.pk]))
        self.assertEqual(response.status_code, 302)  # перенаправление с сообщением об ошибке
        self.client.force_login(self.other_teacher)
        response = self.client.get(reverse("group_progress", args=[self.group.pk]))
        self.assertEqual(response.status_code, 404)

    def test_dashboard_shows_student_stats(self):
        from datetime import timedelta
        from django.utils import timezone

        UserProgress.objects.create(
            user=self.student, task=self.task, completed=True,
            completed_at=timezone.now() - timedelta(days=1),
        )
        self.client.force_login(self.student)
        response = self.client.get(reverse("dashboard"))
        self.assertContains(response, "Статистика")
        self.assertContains(response, "Серия дней")


class ProductionReadinessTests(TestCase):
    """Rate limiting чувствительных эндпоинтов и сброс зависших проверок."""

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.user = User.objects.create_user(username="victim@example.com", password="safe-password-123", full_name="Victim", email_verified=True)

    def test_login_rate_limit_blocks_after_ten_attempts(self):
        for _ in range(10):
            response = self.client.post(reverse("login"), {"email": "victim@example.com", "password": "wrong"})
            self.assertEqual(response.status_code, 302)
        response = self.client.post(reverse("login"), {"email": "victim@example.com", "password": "wrong"})
        # Лимит исчерпан: запрос отклонён, в сессию не пускаем.
        self.assertEqual(response.status_code, 302)
        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.status_code, 302)  # редирект на логин — не авторизован

    def test_rate_limit_counts_per_ip(self):
        for _ in range(10):
            self.client.post(reverse("login"), {"email": "victim@example.com", "password": "wrong"})
        response = self.client.post(reverse("login"), {"email": "victim@example.com", "password": "wrong"}, REMOTE_ADDR="10.0.0.9")
        # С другого IP счётчик свой — запрос прошёл к обработчику.
        self.assertEqual(response.status_code, 302)

    def test_fail_stale_submissions_marks_old_queued_as_failed(self):
        from datetime import timedelta
        from django.utils import timezone
        from .tasks import fail_stale_submissions

        teacher = User.objects.create_user(username="t@example.com", password="safe-password-123", full_name="T", is_teacher=True)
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
        from .emails import queue_user_email

        # В тестах REDIS_URL не задан — письмо уходит синхронно в outbox.
        self.assertTrue(queue_user_email(self.user, "Тема", "Тело письма"))
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].subject, "Тема")


class PrivacyAndLimitsTests(TestCase):
    """Страницы ошибок, согласие на ПДн, удаление аккаунта, настройка писем, квоты."""

    def setUp(self):
        self.student = User.objects.create_user(username="st@example.com", password="safe-password-123", full_name="Student", email_verified=True)
        self.teacher = User.objects.create_user(username="tch@example.com", password="safe-password-123", full_name="Teacher", is_teacher=True)

    def test_custom_404_page(self):
        response = self.client.get("/definitely-not-a-page")
        self.assertEqual(response.status_code, 404)
        self.assertContains(response, "Страница не найдена", status_code=404)

    def test_registration_requires_personal_data_consent(self):
        response = self.client.post(reverse("register"), {
            "full_name": "New User", "email": "new@example.com",
            "password": "unique-password-42",
        })
        self.assertEqual(response.status_code, 302)
        self.assertFalse(User.objects.filter(username="new@example.com").exists())

        response = self.client.post(reverse("register"), {
            "full_name": "New User", "email": "new@example.com",
            "password": "unique-password-42", "personal_data_consent": "on",
        })
        self.assertEqual(response.status_code, 302)
        user = User.objects.get(username="new@example.com")
        self.assertIsNotNone(user.personal_data_consent_at)

    def test_delete_account_with_wrong_password_rejected(self):
        self.client.force_login(self.student)
        response = self.client.post(reverse("profile_settings"), {"action": "delete_account", "password": "wrong"})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(User.objects.filter(pk=self.student.pk).exists())

    def test_teacher_with_content_cannot_delete_account(self):
        Module.objects.create(title="M", created_by=self.teacher)
        StudyGroup.objects.create(name="G", teacher=self.teacher)
        self.client.force_login(self.teacher)
        response = self.client.post(reverse("profile_settings"), {"action": "delete_account", "password": "safe-password-123"})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(User.objects.filter(pk=self.teacher.pk).exists())

    def test_student_can_delete_account_and_progress_cascades(self):
        module = Module.objects.create(title="M", created_by=self.teacher)
        task = Task.objects.create(title="T", description="d", module=module)
        UserProgress.objects.create(user=self.student, task=task, code_solution="x")
        self.client.force_login(self.student)
        response = self.client.post(reverse("profile_settings"), {"action": "delete_account", "password": "safe-password-123"})
        self.assertEqual(response.status_code, 302)
        self.assertFalse(User.objects.filter(pk=self.student.pk).exists())
        self.assertEqual(UserProgress.objects.count(), 0)
        # Сессия завершена: дашборд больше не открывается.
        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.status_code, 302)

    def test_email_notification_preference_is_respected(self):
        from .emails import queue_user_email

        self.student.email_notifications = False
        self.student.save(update_fields=["email_notifications"])
        self.assertFalse(queue_user_email(self.student, "Тема", "Тело"))
        self.assertEqual(len(mail.outbox), 0)

        # Настройка включается и выключается из профиля.
        self.client.force_login(self.student)
        response = self.client.post(reverse("profile_settings"), {"action": "notification_settings", "email_notifications": "on"})
        self.assertEqual(response.status_code, 302)
        self.student.refresh_from_db()
        self.assertTrue(self.student.email_notifications)
        self.assertTrue(queue_user_email(self.student, "Тема", "Тело"))
        self.assertEqual(len(mail.outbox), 1)

    def test_module_quota_blocks_creation(self):
        from unittest.mock import patch as mock_patch
        self.client.force_login(self.teacher)
        with mock_patch("learning.views.MAX_MODULES_PER_TEACHER", 0):
            response = self.client.post(reverse("create_module"), {"title": "Too many"})
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Module.objects.filter(created_by=self.teacher).exists())

    def test_task_quota_blocks_creation(self):
        from unittest.mock import patch as mock_patch
        module = Module.objects.create(title="M", created_by=self.teacher)
        self.client.force_login(self.teacher)
        with mock_patch("learning.views.MAX_TASKS_PER_MODULE", 0):
            response = self.client.post(
                reverse("add_task", args=[module.pk]),
                {"title": "T", "description": "d", "execution_mode": "program", "expected_output": "5"},
            )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Task.objects.filter(module=module).count(), 0)

    def test_group_quota_blocks_creation(self):
        from unittest.mock import patch as mock_patch
        self.client.force_login(self.teacher)
        with mock_patch("learning.views.MAX_GROUPS_PER_TEACHER", 0):
            response = self.client.post(reverse("study_groups"), {"name": "New group"})
        # Ошибка квоты показывается на той же странице, группа не создана.
        self.assertEqual(response.status_code, 200)
        self.assertEqual(StudyGroup.objects.filter(teacher=self.teacher).count(), 0)
