import json

from django.core import mail
from django.test import TestCase
from django.urls import reverse

from learning.models import Module, SiteNotification, StudyGroup, Submission, Task, User, UserProgress
from learning.models import TestCase as TaskTestCase


class TeacherToolsTests(TestCase):
    """Дублирование, сортировка, дедлайны, комментарии, успеваемость, уведомления."""

    def setUp(self):
        self.teacher = User.objects.create_user(
            username="teacher@example.com", password="safe-password-123", full_name="Teacher", is_teacher=True
        )
        self.other_teacher = User.objects.create_user(
            username="other@example.com", password="safe-password-123", full_name="Other", is_teacher=True
        )
        self.student = User.objects.create_user(
            username="student@example.com", password="safe-password-123", full_name="Student"
        )
        self.module = Module.objects.create(title="Python", created_by=self.teacher)
        self.group = StudyGroup.objects.create(name="Group 7A", teacher=self.teacher)
        self.group.students.add(self.student)
        self.module.groups.add(self.group)
        self.task = Task.objects.create(
            title="Add",
            description="Return sum",
            module=self.module,
            execution_mode=Task.EXECUTION_FUNCTION,
            function_name="add",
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
        self.assertTrue(progress.completed)

    def test_duplicate_task_copies_tests_and_quiz(self):
        self.client.force_login(self.teacher)
        response = self.client.post(reverse("duplicate_task", args=[self.task.pk]))
        self.assertEqual(response.status_code, 302)
        copy = Task.objects.get(title="Add (копия)")
        self.assertEqual(copy.module_id, self.module.pk)
        self.assertEqual(copy.cases.count(), 1)
        self.assertEqual(copy.order, 2)

    def test_duplicate_module_copies_tasks(self):
        self.client.force_login(self.teacher)
        response = self.client.post(reverse("duplicate_module", args=[self.module.pk]))
        self.assertEqual(response.status_code, 302)
        copy = Module.objects.get(title="Python (копия)")
        self.assertEqual(copy.tasks.count(), 2)
        self.assertEqual(TaskTestCase.objects.filter(task__module=copy).count(), 1)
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

        from learning.models import AssignmentDeadline
        from learning.tasks import send_deadline_reminders

        self.client.force_login(self.teacher)
        deadline = timezone.localtime(timezone.now() + timedelta(hours=12)).strftime("%d.%m.%Y %H:%M")
        response = self.client.post(
            reverse("study_group_detail", args=[self.group.pk]),
            {"assignment_type": "modules", "module_ids": [str(self.module.pk)], f"module_{self.module.pk}": deadline},
        )
        self.assertEqual(response.status_code, 302)
        saved = AssignmentDeadline.objects.get(group=self.group, module=self.module)
        self.assertFalse(saved.reminder_sent)

        UserProgress.objects.create(user=self.student, task=self.task2, completed=True)
        self.client.force_login(self.student)
        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.status_code, 200)
        # Напоминания отправляет Celery beat, а не открытие дашборда.
        self.assertEqual(len(mail.outbox), 0)
        send_deadline_reminders()
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Дедлайн", mail.outbox[0].subject)
        saved.refresh_from_db()
        self.assertTrue(saved.reminder_sent)
        # Повторный проход не дублирует письма.
        send_deadline_reminders()
        self.assertEqual(len(mail.outbox), 1)

    def test_assignment_deadline_requires_exactly_one_target(self):
        from datetime import timedelta

        from django.db import IntegrityError, transaction
        from django.utils import timezone

        from learning.models import AssignmentDeadline

        due = timezone.now() + timedelta(days=1)
        # IntegrityError обрывает транзакцию теста: каждый случай — в своём savepoint.
        with self.assertRaises(IntegrityError), transaction.atomic():
            AssignmentDeadline.objects.create(group=self.group, deadline=due)
        with self.assertRaises(IntegrityError), transaction.atomic():
            AssignmentDeadline.objects.create(group=self.group, module=self.module, task=self.task, deadline=due)
        with transaction.atomic():
            AssignmentDeadline.objects.create(group=self.group, module=self.module, deadline=due)

    def test_new_assignment_notifies_students_on_site_and_by_email(self):
        other_module = Module.objects.create(title="New module", created_by=self.teacher)
        self.client.force_login(self.teacher)
        response = self.client.post(
            reverse("study_group_detail", args=[self.group.pk]),
            {"assignment_type": "modules", "module_ids": [str(other_module.pk)]},
        )
        self.assertEqual(response.status_code, 302)
        notification = SiteNotification.objects.get(
            recipient=self.student, notification_type=SiteNotification.TYPE_ASSIGNMENT
        )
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
        from learning.models import TaskComment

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
        self.assertEqual(
            SiteNotification.objects.filter(
                recipient=self.student, notification_type=SiteNotification.TYPE_COMMENT
            ).count(),
            1,
        )
        self.assertEqual(len(mail.outbox), 1)

        self.client.force_login(self.student)
        response = self.client.get(reverse("task_editor", args=[self.task.pk]))
        self.assertContains(response, "Комментарий преподавателя")
        self.assertContains(response, "Проверьте тип возвращаемого значения.")

    def test_group_progress_denied_for_student_and_foreign_teacher(self):
        self.client.force_login(self.student)
        response = self.client.get(reverse("group_progress", args=[self.group.pk]))
        self.assertEqual(response.status_code, 302)
        self.client.force_login(self.other_teacher)
        response = self.client.get(reverse("group_progress", args=[self.group.pk]))
        self.assertEqual(response.status_code, 404)

    def test_dashboard_shows_student_stats(self):
        from datetime import timedelta

        from django.utils import timezone

        UserProgress.objects.create(
            user=self.student,
            task=self.task,
            completed=True,
            completed_at=timezone.now() - timedelta(days=1),
        )
        self.client.force_login(self.student)
        response = self.client.get(reverse("dashboard"))
        self.assertContains(response, "Статистика")
        self.assertContains(response, "Серия дней")
