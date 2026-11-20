import json
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.urls import reverse

from learning.models import Module, StudyGroup, Submission, Task, User, UserProgress
from learning.models import TestCase as TaskTestCase
from learning.tasks import execute_submission


class SubmissionViewsTests(TestCase):
    def setUp(self):
        self.teacher = User.objects.create_user(
            username="teacher", password="safe-password-123", full_name="Teacher", is_teacher=True
        )
        self.student = User.objects.create_user(username="student", password="safe-password-123", full_name="Student")
        self.module = Module.objects.create(title="Python", created_by=self.teacher)
        self.group = StudyGroup.objects.create(name="Test group", teacher=self.teacher)
        self.group.students.add(self.student)
        self.module.groups.add(self.group)
        self.task = Task.objects.create(
            title="Add",
            description="Return sum",
            module=self.module,
            execution_mode=Task.EXECUTION_FUNCTION,
            function_name="add",
            allowed_languages=["python", "javascript"],
        )
        TaskTestCase.objects.create(task=self.task, input_data=[2, 3], expected_value=5, visibility="public", order=0)
        TaskTestCase.objects.create(task=self.task, input_data=[-1, 1], expected_value=0, visibility="hidden", order=1)

    def test_submission_is_queued_and_not_executed_in_web_process(self):
        self.client.force_login(self.student)
        with patch("learning.views.tasks.execute_submission.delay") as enqueue:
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
        with patch("learning.views.tasks.execute_submission.delay") as enqueue:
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
        response = self.client.post(
            reverse("add_task", args=[self.module.pk]),
            {
                "title": "Subtract",
                "description": "Return a difference",
                "examples": "",
                "execution_mode": "function",
                "function_name": "subtract",
                "function_parameters": '["a", "b"]',
                "return_type": "number",
                "allowed_languages": ["python", "javascript"],
                "feedback_mode": "detailed",
                "test_cases_json": json.dumps(
                    [
                        {"args": [5, 2], "expected": 3, "visibility": "public", "points": 1},
                        {"args": [0, 5], "expected": -5, "visibility": "hidden", "points": 2},
                    ]
                ),
            },
        )
        self.assertEqual(response.status_code, 302)
        created = Task.objects.get(title="Subtract")
        self.assertEqual(created.execution_mode, Task.EXECUTION_FUNCTION)
        self.assertEqual(created.function_parameters, ["a", "b"])
        self.assertEqual(created.cases.count(), 2)
        self.assertEqual(created.cases.filter(visibility="hidden").get().points, 2)


class SubmissionTaskTests(TestCase):
    def setUp(self):
        self.teacher = User.objects.create_user(
            username="teacher", password="safe-password-123", full_name="Teacher", is_teacher=True
        )
        self.student = User.objects.create_user(username="student", password="safe-password-123", full_name="Student")
        self.module = Module.objects.create(title="Python", created_by=self.teacher)
        self.group = StudyGroup.objects.create(name="Test group", teacher=self.teacher)
        self.group.students.add(self.student)
        self.module.groups.add(self.group)
        self.task = Task.objects.create(
            title="Add",
            description="Return sum",
            module=self.module,
            execution_mode=Task.EXECUTION_FUNCTION,
            function_name="add",
            allowed_languages=["python"],
            feedback_mode=Task.FEEDBACK_DETAILED,
        )
        TaskTestCase.objects.create(
            task=self.task, input_data=[2, 3], expected_value=5, visibility="public", points=2, order=0
        )
        TaskTestCase.objects.create(
            task=self.task, input_data=[-1, 1], expected_value=0, visibility="hidden", points=3, order=1
        )
        self.submission = Submission.objects.create(
            user=self.student, task=self.task, language="python", code="def add(a, b): return a+b"
        )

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
    def test_completed_submission_is_not_reprocessed_on_duplicate_delivery(self, runner):
        runner.return_value = [
            {"passed": True, "expected": 5, "output": 5},
            {"passed": True, "expected": 0, "output": 0},
        ]
        execute_submission.run(self.submission.pk)
        execute_submission.run(self.submission.pk)
        runner.assert_called_once()
        self.submission.refresh_from_db()
        self.assertEqual(self.submission.status, Submission.STATUS_COMPLETED)

    @override_settings(RUNNER_TOKEN="unit-test-token")
    @patch("learning.tasks.execute_in_runner")
    def test_failed_submission_is_not_reprocessed(self, runner):
        from django.utils import timezone

        Submission.objects.filter(pk=self.submission.pk).update(
            status=Submission.STATUS_FAILED,
            error_message="old failure",
            finished_at=timezone.now(),
        )
        result = execute_submission.run(self.submission.pk)
        runner.assert_not_called()
        self.assertEqual(result, Submission.STATUS_FAILED)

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


class MultiLanguageTaskTests(TestCase):
    def setUp(self):
        self.teacher = User.objects.create_user(
            username="teacher-langs", password="safe-password-123", full_name="Teacher", is_teacher=True
        )
        self.student = User.objects.create_user(
            username="student-langs", password="safe-password-123", full_name="Student"
        )
        self.module = Module.objects.create(title="Languages", created_by=self.teacher)
        self.group = StudyGroup.objects.create(name="Languages group", teacher=self.teacher)
        self.group.students.add(self.student)
        self.module.groups.add(self.group)
        self.task = Task.objects.create(
            title="Read two numbers",
            description="Add two numbers",
            module=self.module,
            execution_mode=Task.EXECUTION_PROGRAM,
            allowed_languages=["python", "javascript", "csharp", "java", "cpp"],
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
        response = self.client.post(
            reverse("edit_task", args=[self.task.pk]),
            {
                "title": "Read two numbers",
                "description": "Add two numbers",
                "examples": "",
                "execution_mode": "program",
                "allowed_languages": ["csharp", "java", "cpp"],
                "feedback_mode": "detailed",
                "return_type": "any",
                "function_parameters": "[]",
                "test_cases_json": json.dumps([{"input": "2 3", "expected": "5", "visibility": "public", "points": 1}]),
            },
        )
        self.assertEqual(response.status_code, 302)
        self.task.refresh_from_db()
        self.assertEqual(self.task.allowed_languages, ["csharp", "java", "cpp"])

    def test_code_check_accepts_cpp_for_task(self):
        self.client.force_login(self.student)
        with patch("learning.views.tasks.execute_submission.delay") as enqueue:
            response = self.client.post(
                reverse("check_code"),
                data=json.dumps(
                    {
                        "task_id": self.task.pk,
                        "language": "cpp",
                        "code": "#include <iostream>\nint main(){int a,b; std::cin>>a>>b; std::cout<<a+b;}",
                    }
                ),
                content_type="application/json",
            )
        self.assertEqual(response.status_code, 202)
        enqueue.assert_called_once()
