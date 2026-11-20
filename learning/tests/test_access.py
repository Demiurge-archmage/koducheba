from django.test import TestCase
from django.urls import reverse

from learning.models import Module, StudyGroup, Task, User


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
        self.teacher = User.objects.create_user(
            username="content-teacher", password="safe-password-123", full_name="Teacher", is_teacher=True
        )
        self.student_a = User.objects.create_user(
            username="group-a-student", password="safe-password-123", full_name="Student A"
        )
        self.student_b = User.objects.create_user(
            username="group-b-student", password="safe-password-123", full_name="Student B"
        )
        self.group_a = StudyGroup.objects.create(name="Group A", teacher=self.teacher)
        self.group_b = StudyGroup.objects.create(name="Group B", teacher=self.teacher)
        self.group_a.students.add(self.student_a)
        self.group_b.students.add(self.student_b)
        self.module = Module.objects.create(title="Assigned module", created_by=self.teacher)
        self.module.groups.add(self.group_a)
        self.task_in_module = Task.objects.create(
            title="Inherited task", description="Task", module=self.module, allowed_languages=["python"]
        )
        self.task_override = Task.objects.create(
            title="Only group B", description="Task", module=self.module, allowed_languages=["python"]
        )
        self.task_override.groups.add(self.group_b)
        self.unassigned_module = Module.objects.create(title="Private module", created_by=self.teacher)
        self.unassigned_task = Task.objects.create(
            title="Private task", description="Task", module=self.unassigned_module, allowed_languages=["python"]
        )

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
