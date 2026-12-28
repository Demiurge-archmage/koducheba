import os
import unittest

from django.conf import settings
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.urls import reverse

from learning.models import Module, StudyGroup, Task, User
from learning.models import TestCase as TaskTestCase

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

BROWSER_TESTS_ENABLED = os.environ.get("RUN_BROWSER_TESTS") == "1" and sync_playwright is not None


@unittest.skipUnless(BROWSER_TESTS_ENABLED, "Set RUN_BROWSER_TESTS=1 and install Playwright to run browser tests")
class EditorLayoutBrowserTests(StaticLiveServerTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = "true"
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def setUp(self):
        self.teacher = User.objects.create_user(
            username="browser-teacher",
            password="safe-password-123",
            full_name="Teacher",
            is_teacher=True,
        )
        self.student = User.objects.create_user(
            username="browser-student",
            password="safe-password-123",
            full_name="Student",
        )
        self.module = Module.objects.create(title="Python", created_by=self.teacher)
        self.group = StudyGroup.objects.create(name="Browser group", teacher=self.teacher)
        self.group.students.add(self.student)
        self.module.groups.add(self.group)
        self.task = Task.objects.create(
            title="Сумма двух чисел",
            description="Реализуйте функцию add_numbers(a, b), возвращающую сумму двух чисел.",
            examples="add_numbers(2, 3) = 5",
            module=self.module,
            execution_mode=Task.EXECUTION_FUNCTION,
            function_name="add_numbers",
            function_parameters=["a", "b"],
            return_type="number",
            allowed_languages=["python"],
        )
        TaskTestCase.objects.create(
            task=self.task,
            input_data=[2, 3],
            expected_value=5,
            visibility="public",
            order=0,
        )

    def test_editor_sections_stay_stacked_at_desktop_and_mobile_widths(self):
        self.client.force_login(self.student)
        context = self.browser.new_context(viewport={"width": 1920, "height": 1080})
        context.add_cookies(
            [
                {
                    "name": settings.SESSION_COOKIE_NAME,
                    "value": self.client.cookies[settings.SESSION_COOKIE_NAME].value,
                    "url": self.live_server_url,
                    "httpOnly": True,
                    "sameSite": "Lax",
                }
            ]
        )
        page = context.new_page()
        page.goto(self.live_server_url + reverse("task_editor", args=[self.task.pk]), wait_until="networkidle")

        sections = page.locator("#editor-stack > section")
        self.assertGreaterEqual(sections.count(), 2)
        for width, height in ((390, 844), (1366, 768), (1920, 1080)):
            with self.subTest(width=width):
                page.set_viewport_size({"width": width, "height": height})
                condition = sections.nth(0).bounding_box()
                editor = sections.nth(1).bounding_box()
                self.assertLessEqual(condition["y"] + condition["height"], editor["y"])
                self.assertAlmostEqual(condition["width"], editor["width"], delta=1)
                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))
        context.close()

    def test_check_solution_sends_request_and_shows_results(self):
        """Регрессия: запрос проверки уходит на сервер и результат отображается
        (раньше fetch падал с «GET Request cannot have a body» до отправки)."""
        from unittest.mock import patch

        from django.utils import timezone

        from learning.models import Submission

        def complete_immediately(submission_id):
            Submission.objects.filter(pk=submission_id).update(
                status=Submission.STATUS_COMPLETED,
                score=1,
                max_score=1,
                results=[{"test_number": 1, "passed": True, "visibility": "public", "expected": 5, "output": 5}],
                finished_at=timezone.now(),
            )

        self.client.force_login(self.student)
        context = self.browser.new_context(viewport={"width": 1366, "height": 768})
        context.add_cookies(
            [
                {
                    "name": settings.SESSION_COOKIE_NAME,
                    "value": self.client.cookies[settings.SESSION_COOKIE_NAME].value,
                    "url": self.live_server_url,
                    "httpOnly": True,
                    "sameSite": "Lax",
                }
            ]
        )
        with patch("learning.views.tasks.execute_submission") as enqueue:
            enqueue.delay.side_effect = complete_immediately
            page = context.new_page()
            page.goto(self.live_server_url + reverse("task_editor", args=[self.task.pk]), wait_until="networkidle")
            code_text = "def add_numbers(a, b): return a + b"
            # При подключённом CodeMirror textarea скрыта: вводим код через сам CodeMirror,
            # затем проверяем его штатную синхронизацию обратно в textarea (#code).
            page.evaluate(
                """(code) => {
                    const cm = document.querySelector('.CodeMirror')?.CodeMirror;
                    if (cm) {
                        cm.setValue(code);
                    } else {
                        const el = document.getElementById('code');
                        el.value = code;
                        el.dispatchEvent(new Event('input', { bubbles: true }));
                    }
                }""",
                code_text,
            )
            self.assertEqual(page.input_value("#code"), code_text)
            page.click("#check-button")
            page.wait_for_selector("#results-section:not([hidden])", timeout=10000)
            # Опрос статуса идёт ~раз в секунду: ждём итоговый заголовок.
            page.wait_for_function(
                "['Все проверки пройдены', 'Есть ошибки', 'Не удалось проверить решение']"
                ".some(t => document.getElementById('results-title').textContent.includes(t))",
                timeout=10000,
            )
            self.assertIn("Все проверки пройдены", page.text_content("#results-title"))
            results_text = page.text_content("#results-section")
            self.assertNotIn("Request cannot have a body", results_text)
            self.assertIn("пройден", results_text)
        context.close()
