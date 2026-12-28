import json
import re
from unittest.mock import patch

from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings

from learning.models import (
    ApiToken,
    GroupInvitation,
    Module,
    QuizQuestion,
    StudyGroup,
    Task,
    TrustedDevice,
    User,
    UserProgress,
)
from learning.models import TestCase as TaskTestCase

JSON = "application/json"


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend", CELERY_TASK_ALWAYS_EAGER=True)
class DesktopApiTests(TestCase):
    def setUp(self):
        cache.clear()
        self.teacher = User.objects.create_user(
            username="teacher@example.com",
            email="teacher@example.com",
            password="teacher-pass-123",
            full_name="Преподаватель",
            is_teacher=True,
            email_verified=True,
        )
        self.student = User.objects.create_user(
            username="student@example.com",
            email="student@example.com",
            password="student-pass-123",
            full_name="Ученик Тестовый",
            email_verified=True,
        )
        self.module = Module.objects.create(title="Основы Python", description="Модуль", created_by=self.teacher)
        self.private_module = Module.objects.create(title="Приватный модуль", created_by=self.teacher)
        self.group = StudyGroup.objects.create(name="Группа А", teacher=self.teacher)
        self.group.students.add(self.student)
        self.module.groups.add(self.group)

        self.task = Task.objects.create(
            title="Сумма",
            description="Сложите числа",
            examples="2 3 -> 5",
            module=self.module,
            execution_mode=Task.EXECUTION_FUNCTION,
            function_name="add_numbers",
            function_parameters=["a", "b"],
            return_type="number",
            allowed_languages=["python"],
        )
        TaskTestCase.objects.create(
            task=self.task, input_data=[2, 3], expected_value=5, visibility="public", points=1, order=0
        )
        TaskTestCase.objects.create(
            task=self.task,
            input_data=[987654321, 123456789],
            expected_value=1111111110,
            visibility="hidden",
            points=2,
            order=1,
        )
        self.quiz_q = QuizQuestion.objects.create(
            task=self.task,
            text="2+2?",
            options=["3", "4", "5"],
            correct_option=1,
            points=2,
            order=0,
        )

    def _login_token(self, device_token="dev-device-secret"):
        response = self.client.post(
            "/api/v1/auth/login",
            data=json.dumps(
                {"email": "student@example.com", "password": "student-pass-123", "device_token": device_token}
            ),
            content_type=JSON,
            HTTP_ACCEPT=JSON,
        )
        return response

    def _full_login(self, device_token="dev-device-secret"):
        first = self._login_token(device_token)
        if first.json()["status"] == "verification_required":
            body = mail.outbox[-1].body
            code = re.search(r"Код для входа: (\d{6})", body).group(1)
            verified = self.client.post(
                "/api/v1/auth/verify",
                data=json.dumps(
                    {
                        "challenge_id": first.json()["challenge_id"],
                        "code": code,
                        "device_token": device_token,
                        "device_name": "Тестовый ПК",
                    }
                ),
                content_type=JSON,
                HTTP_ACCEPT=JSON,
            )
            self.assertEqual(verified.status_code, 200, verified.content)
            return verified.json()["token"]
        self.assertEqual(first.status_code, 200, first.content)
        return first.json()["token"]

    def _auth(self, token):
        return {"HTTP_AUTHORIZATION": f"Bearer {token}", "HTTP_ACCEPT": JSON}

    def test_email_code_login_trusted_device_and_logout(self):
        bad = self.client.post(
            "/api/v1/auth/login",
            data=json.dumps({"email": "student@example.com", "password": "wrong", "device_token": "d1"}),
            content_type=JSON,
        )
        self.assertEqual(bad.status_code, 401)
        self.assertEqual(len(mail.outbox), 0)

        first = self._login_token("d1")
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json()["status"], "verification_required")
        self.assertEqual(len(mail.outbox), 1)
        code = re.search(r"Код для входа: (\d{6})", mail.outbox[-1].body).group(1)
        challenge_id = first.json()["challenge_id"]

        wrong = self.client.post(
            "/api/v1/auth/verify",
            data=json.dumps({"challenge_id": challenge_id, "code": "000000" if code != "000000" else "111111"}),
            content_type=JSON,
        )
        self.assertEqual(wrong.status_code, 400)

        ok = self.client.post(
            "/api/v1/auth/verify",
            data=json.dumps({"challenge_id": challenge_id, "code": code, "device_token": "d1"}),
            content_type=JSON,
        )
        self.assertEqual(ok.status_code, 200)
        token = ok.json()["token"]
        self.assertTrue(token.startswith("kpc_"))
        self.assertEqual(ApiToken.objects.filter(user=self.student).count(), 1)
        self.assertTrue(TrustedDevice.objects.filter(user=self.student).exists())

        # Повторный вход с того же доверенного устройства — без письма с кодом.
        second = self._login_token("d1")
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.json()["status"], "ok")
        self.assertEqual(len(mail.outbox), 1)

        # CSRF для Bearer-запросов не нужен.
        sync = self.client.get("/api/v1/sync", **self._auth(token))
        self.assertEqual(sync.status_code, 200)
        out = self.client.post("/api/v1/auth/logout", data="{}", content_type=JSON, **self._auth(token))
        self.assertEqual(out.status_code, 200)
        self.assertEqual(self.client.get("/api/v1/sync", **self._auth(token)).status_code, 401)
        self.assertEqual(self.client.get("/api/v1/sync").status_code, 401)

    def test_sync_visibility_and_secret_tests_not_exposed_to_student(self):
        token = self._full_login()
        progress = UserProgress.objects.create(
            user=self.student, task=self.task, completed=True, code_solution="def add_numbers(a,b): return a+b"
        )
        resp = self.client.get("/api/v1/sync", **self._auth(token))
        self.assertEqual(resp.status_code, 200)
        raw = resp.content.decode("utf-8")
        self.assertIn("Основы Python", raw)
        self.assertNotIn("Приватный модуль", raw)
        # Эталонный ответ скрытого теста не уходит клиенту, а входные данные нужны для локального прогона.
        self.assertNotIn("1111111110", raw)
        self.assertIn("987654321", raw)
        self.assertNotIn('"correct_option"', raw)

        data = resp.json()
        self.assertEqual(len(data["modules"]), 1)
        task_payload = data["modules"][0]["tasks"][0]
        self.assertEqual(task_payload["id"], self.task.pk)
        self.assertTrue(task_payload["completed"])
        self.assertEqual(task_payload["saved_code"], progress.code_solution)
        self.assertEqual(len(task_payload["test_cases"]), 2)
        self.assertTrue(all(tc["expected"] is None for tc in task_payload["test_cases"]))
        self.assertEqual(task_payload["hidden_test_count"], 1)
        self.assertIsNone(task_payload["quiz_questions"][0].get("correct_option"))

        # Преподаватель видит правильный ответ бланка и свои модули.
        teacher_token = self._login_teacher_token()
        t_resp = self.client.get("/api/v1/sync", **self._auth(teacher_token)).json()
        t_task = t_resp["modules"][0]["tasks"][0]
        self.assertEqual(t_task["quiz_questions"][0]["correct_option"], 1)
        self.assertEqual(len(t_task["test_cases"]), 2)

    def _login_teacher_token(self):
        first = self.client.post(
            "/api/v1/auth/login",
            data=json.dumps({"email": "teacher@example.com", "password": "teacher-pass-123"}),
            content_type=JSON,
        )
        challenge_id = first.json()["challenge_id"]
        code = re.search(r"Код для входа: (\d{6})", mail.outbox[-1].body).group(1)
        verified = self.client.post(
            "/api/v1/auth/verify",
            data=json.dumps({"challenge_id": challenge_id, "code": code}),
            content_type=JSON,
        )
        return verified.json()["token"]

    def test_save_code_and_server_check_masks_hidden_results(self):
        token = self._full_login()
        saved = self.client.post(
            "/api/v1/save_code",
            data=json.dumps({"task_id": self.task.pk, "code": "saved draft"}),
            content_type=JSON,
            **self._auth(token),
        )
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(UserProgress.objects.get(user=self.student, task=self.task).code_solution, "saved draft")

        fake_runner = [
            {"passed": True, "output": 5, "expected": 5},
            {"passed": True, "output": 1111111110, "expected": 1111111110},
        ]
        with patch("learning.tasks.execute_in_runner", return_value=fake_runner):
            checked = self.client.post(
                "/api/v1/check_code",
                data=json.dumps(
                    {"task_id": self.task.pk, "code": "def add_numbers(a,b): return a+b", "language": "python"}
                ),
                content_type=JSON,
                **self._auth(token),
            )
        self.assertEqual(checked.status_code, 202, checked.content)
        sid = checked.json()["submission_id"]

        st = self.client.get(f"/api/v1/submissions/{sid}", **self._auth(token))
        self.assertEqual(st.status_code, 200)
        body = st.json()
        self.assertEqual(body["status"], "completed")
        self.assertTrue(body["all_passed"])
        self.assertTrue(body["completed"])
        self.assertEqual(len(body["results"]), 2)
        hidden_item = body["results"][1]
        self.assertFalse(hidden_item["visibility"] == "public")
        self.assertNotIn("output", hidden_item)
        self.assertNotIn("expected", hidden_item)
        self.assertTrue(UserProgress.objects.get(user=self.student, task=self.task).completed)

        quiz = self.client.post(
            f"/api/v1/quiz/{self.task.pk}",
            data=json.dumps({"answers": {str(self.quiz_q.pk): 1}}),
            content_type=JSON,
            **self._auth(token),
        )
        self.assertEqual(quiz.status_code, 200)
        self.assertEqual(quiz.json()["score"], 2)
        self.assertTrue(quiz.json()["passed"])

    def test_group_invitation_respond_via_api(self):
        invitation = GroupInvitation.objects.create(group=self.group, student=self.student, invited_by=self.teacher)
        token = self._full_login()
        resp = self.client.post(
            f"/api/v1/group-invitations/{invitation.pk}/respond",
            data=json.dumps({"response": "accept"}),
            content_type=JSON,
            **self._auth(token),
        )
        self.assertEqual(resp.status_code, 200, resp.content)
        invitation.refresh_from_db()
        self.assertEqual(invitation.status, GroupInvitation.STATUS_ACCEPTED)
        self.assertTrue(self.group.students.filter(pk=self.student.pk).exists())

        again = self.client.post(
            f"/api/v1/group-invitations/{invitation.pk}/respond",
            data=json.dumps({"response": "reject"}),
            content_type=JSON,
            **self._auth(token),
        )
        self.assertEqual(again.status_code, 409)

    def test_theme_sync(self):
        token = self._full_login()
        r = self.client.post(
            "/api/v1/me/theme",
            data=json.dumps({"mode": "dark"}),
            content_type=JSON,
            **self._auth(token),
        )
        self.assertEqual(r.status_code, 200)
        self.student.refresh_from_db()
        self.assertEqual(self.student.theme_mode, "dark")

    def test_verify_local_compares_on_server_and_ignores_client_passed_flags(self):
        token = self._full_login()

        # Неверное число результатов.
        bad_len = self.client.post(
            "/api/v1/verify_local",
            data=json.dumps(
                {"task_id": self.task.pk, "code": "code", "language": "python", "results": [{"output": 5}]}
            ),
            content_type=JSON,
            **self._auth(token),
        )
        self.assertEqual(bad_len.status_code, 400)

        # Клиент пытается подсунуть passed=True при неверных значениях и неверном типе.
        spoof = self.client.post(
            "/api/v1/verify_local",
            data=json.dumps(
                {
                    "task_id": self.task.pk,
                    "code": "wrong",
                    "language": "python",
                    "results": [
                        {"output": "5", "passed": True, "runtime_error": False},
                        {"output": 0, "passed": True},
                    ],
                }
            ),
            content_type=JSON,
            **self._auth(token),
        )
        self.assertEqual(spoof.status_code, 200, spoof.content)
        body = spoof.json()
        self.assertFalse(body["all_passed"])
        self.assertFalse(body["completed"])
        self.assertEqual(body["score"], 0)
        self.assertTrue(all(not r["passed"] for r in body["results"]))
        self.assertNotIn("output", body["results"][1])
        self.assertFalse(UserProgress.objects.get(user=self.student, task=self.task).completed)

        # Один публичный прошёл, скрытый нет: детали только публичного.
        partial = self.client.post(
            "/api/v1/verify_local",
            data=json.dumps(
                {
                    "task_id": self.task.pk,
                    "code": "partial",
                    "language": "python",
                    "results": [{"output": 5, "runtime_error": False}, {"output": 0, "runtime_error": False}],
                }
            ),
            content_type=JSON,
            **self._auth(token),
        ).json()
        self.assertEqual(partial["score"], 1)
        self.assertFalse(partial["all_passed"])
        self.assertEqual(partial["results"][0]["expected"], 5)
        self.assertNotIn("output", partial["results"][1])

        # Верные значения всех тестов (включая скрытый) засчитываются на сервере.
        full = self.client.post(
            "/api/v1/verify_local",
            data=json.dumps(
                {
                    "task_id": self.task.pk,
                    "code": "def add_numbers(a, b): return a + b",
                    "language": "python",
                    "results": [
                        {"output": 5, "runtime_error": False},
                        {"output": 1111111110, "runtime_error": False},
                    ],
                }
            ),
            content_type=JSON,
            **self._auth(token),
        ).json()
        self.assertTrue(full["all_passed"])
        self.assertTrue(full["completed"])
        self.assertTrue(full["new_completion"])
        self.assertEqual(full["score"], 3)
        self.assertEqual(full["max_score"], 3)
        self.assertTrue(UserProgress.objects.get(user=self.student, task=self.task).completed)

        # Режим summary не раскрывает даже публичные детали.
        self.task.feedback_mode = Task.FEEDBACK_SUMMARY
        self.task.save(update_fields=["feedback_mode"])
        summary = self.client.post(
            "/api/v1/verify_local",
            data=json.dumps(
                {
                    "task_id": self.task.pk,
                    "code": "def add_numbers(a, b): return a + b",
                    "language": "python",
                    "results": [{"output": 5}, {"output": 1111111110}],
                }
            ),
            content_type=JSON,
            **self._auth(token),
        ).json()
        self.assertTrue(summary["all_passed"])
        self.assertNotIn("expected", summary["results"][0])
        self.assertNotIn("output", summary["results"][0])

    def test_unread_count_endpoint(self):
        token = self._full_login()
        from learning.models import SiteNotification

        SiteNotification.objects.create(
            recipient=self.student,
            notification_type=SiteNotification.TYPE_ASSIGNMENT,
            message="Тестовое уведомление",
        )
        r = self.client.get("/api/v1/notifications/unread-count", **self._auth(token))
        self.assertEqual(r.status_code, 200)
        self.assertGreaterEqual(r.json()["unread"], 1)
        self.client.post("/api/v1/notifications/read", data="{}", content_type=JSON, **self._auth(token))
        r2 = self.client.get("/api/v1/notifications/unread-count", **self._auth(token))
        self.assertEqual(r2.json()["unread"], 0)
