from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

User = get_user_model()


class ThemeFixTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="student", password="pass1234", full_name="Очень Длинное Фамилия Имя Отчество"
        )
        self.client = Client()

    def test_index_anonymous_ok(self):
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "data-theme=")

    def test_dashboard_authenticated_ok(self):
        self.client.login(username="student", password="pass1234")
        resp = self.client.get(reverse("dashboard"))
        self.assertEqual(resp.status_code, 200)

    def test_set_theme_requires_post(self):
        resp = self.client.get(reverse("set_theme"))
        self.assertEqual(resp.status_code, 405)

    def test_set_theme_guest_cookie(self):
        resp = self.client.post(reverse("set_theme"), {"mode": "dark"})
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp.cookies["ui_theme"].value, "dark")

    def test_set_theme_invalid_mode_falls_back_light(self):
        resp = self.client.post(reverse("set_theme"), {"mode": "<script>alert(1)</script>"})
        self.assertEqual(resp.cookies["ui_theme"].value, "light")

    def test_legacy_auto_mode_treated_as_light(self):
        self.client.cookies["ui_theme"] = "auto"
        page = self.client.get("/")
        self.assertContains(page, 'data-theme="light"')
        self.assertNotContains(page, 'data-theme="auto"')
        self.assertNotContains(page, "theme-state")

    def test_default_theme_is_light_and_button_alternates(self):
        page = self.client.get("/")
        self.assertContains(page, 'data-theme="light"')
        self.client.login(username="student", password="pass1234")
        page = self.client.get(reverse("dashboard"))
        self.assertContains(page, 'data-theme="light"')
        self.assertContains(page, 'value="dark"')
        self.client.cookies["ui_theme"] = "dark"
        dark_page = self.client.get(reverse("dashboard"))
        self.assertContains(dark_page, 'data-theme="dark"')
        self.assertContains(dark_page, 'value="light"')

    def test_set_theme_saves_for_user(self):
        self.client.login(username="student", password="pass1234")
        self.client.post(reverse("set_theme"), {"mode": "dark"})
        self.user.refresh_from_db()
        self.assertEqual(self.user.theme_mode, "dark")
        page = self.client.get(reverse("dashboard"))
        self.assertContains(page, 'data-theme="dark"')

    def test_open_redirect_blocked(self):
        resp = self.client.post(reverse("set_theme"), {"mode": "dark", "next": "http://evil.example.com/"})
        self.assertEqual(resp.url, "/")

    def test_unread_count_badge_renders(self):
        from learning.models import SiteNotification

        self.client.login(username="student", password="pass1234")
        SiteNotification.objects.create(recipient=self.user, message="Привет")
        page = self.client.get(reverse("dashboard"))
        self.assertContains(page, "menu-badge")
