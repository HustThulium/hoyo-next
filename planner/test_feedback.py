import sqlite3
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import Event, Feedback, Game, Kind, RedeemCode
from .schedule import move_to_bin


@override_settings(STATS_FILE=None, API_RATE_LIMIT=60, API_TRUSTED_PROXIES=set())
class FeedbackTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.game = Game.objects.first()
        cls.staff = get_user_model().objects.create_superuser("maintainer")
        cls.event = Event.objects.create(title="前瞻", day=timezone.localdate(), kind=Kind.objects.first(),
                                         published=True, note="后台备注")
        cls.code = RedeemCode.objects.create(game=cls.game, status="published", code="TRIAL", source="内部来源")

    def setUp(self):
        tmp = self.enterContext(TemporaryDirectory())
        self.enterContext(self.settings(API_RATE_FILE=Path(tmp) / "rate.sqlite3"))
        self.client = Client(enforce_csrf_checks=True)
        self.url = reverse("timeline")
        self.inbox = reverse("inbox")
        self.headers = {"Origin": "http://testserver", "X-HoYo-Feedback": "1"}

    def post(self, kind="correction", target="", message="时间有误", **extra):
        return self.client.post(self.url, {"kind": kind, "target": target, "message": message, **extra},
                                content_type="application/json", headers=self.headers)

    def test_optional_target_and_unicode_boundary(self):
        for kind in ("message", "correction"):
            text = "🐾" * 2000
            response = self.post(kind, message=text)
            self.assertEqual(response.status_code, 201)
            self.assertEqual(response.json(), {"ok": True})
            self.assertIn("no-store", response["Cache-Control"])
            self.assertNotIn("Access-Control-Allow-Origin", response)
            self.assertFalse(response.cookies)
            self.assertEqual(Feedback.objects.get(kind=kind, code=None, event=None).message, text)
            self.assertEqual(self.post(kind, message=text + "字").status_code, 400)

    def test_reject_malformed_and_unexpected_fields(self):
        for data in ({"message": " \n "}, {"message": [1]}, {"kind": "other"},
                     {"handled": True}, {"kind": "message", "target": f"event:{self.event.pk}"}):
            self.assertEqual(self.post(**data).status_code, 400)
        self.assertFalse(Feedback.objects.exists())

    def test_json_and_size_errors(self):
        for data, status in [(b"[]", 400), (b"{", 400), (b"x" * 32769, 413),
                             (b'{"kind":"message","message":"\\ud800"}', 400)]:
            response = self.client.post(self.url, data, content_type="application/json", headers=self.headers)
            self.assertEqual(response.status_code, status)
        self.assertFalse(Feedback.objects.exists())

    def test_same_origin_only_including_proxy(self):
        self.assertEqual(self.client.post(self.url, headers=self.headers).status_code, 415)
        self.assertEqual(self.client.options(self.url).status_code, 405)
        self.headers["Origin"] = "https://other.example"
        self.assertEqual(self.post().status_code, 403)
        self.headers = {"Origin": "http://testserver"}
        self.assertEqual(self.post().status_code, 403)
        self.headers = {"Origin": "https://testserver", "X-Forwarded-Proto": "https", "X-HoYo-Feedback": "1"}
        self.assertEqual(self.post().status_code, 403)
        with self.settings(API_TRUSTED_PROXIES={"127.0.0.1"}):
            self.assertEqual(self.post().status_code, 201)
        self.assertEqual(Feedback.objects.count(), 1)

    @override_settings(API_RATE_LIMIT=1)
    def test_rate_limit_independent_from_api(self):
        with patch("planner.api_http.time.time", return_value=125):
            for _ in range(5):
                self.assertEqual(self.post().status_code, 201)
            self.headers["X-Real-IP"] = "192.0.2.2"
            result = self.post()
            self.assertEqual(result.status_code, 429)
            self.assertEqual(result["Retry-After"], "55")
            self.assertEqual(self.client.get(self.url + "api/v1/events").status_code, 200)
            with self.settings(API_TRUSTED_PROXIES={"127.0.0.1"}):
                self.assertEqual(self.post().status_code, 201)
        with patch("planner.feedback.consume", side_effect=sqlite3.OperationalError):
            self.assertEqual(self.post().status_code, 503)
        self.assertEqual(Feedback.objects.count(), 6)

    def test_event_publication_and_recycle_bin(self):
        target = f"event:{self.event.pk}"
        self.assertEqual(self.post(target=target).status_code, 201)
        item = Feedback.objects.get()
        self.assertEqual(item.event, self.event)
        self.assertIn("通用事件 · 前瞻", item.target_label)
        for fields in ({"published": False}, {"published": True, "cancelled": True}):
            Event.objects.filter(pk=self.event.pk).update(**fields)
            self.assertEqual(self.post(target=target).status_code, 409)
        Event.objects.filter(pk=self.event.pk).update(cancelled=False)
        move_to_bin(self.event)
        self.assertEqual(self.post(target=target).status_code, 409)
        self.assertEqual(self.post(target="event:9999999999999999999").status_code, 409)
        self.client.force_login(self.staff)
        page = self.client.get(self.inbox)
        self.assertContains(page, "前瞻（已移除）")
        self.assertNotContains(page, "后台备注")
        self.assertEqual(Feedback.objects.count(), 1)

    def test_codes_checked_at_submission_and_label_survives_edits(self):
        target = f"code:{self.code.copy_key.hex}"
        self.assertEqual(self.post(target=target).status_code, 201)
        self.assertEqual(Feedback.objects.get().code, self.code)
        for attrs in ({"status": "withdrawn"}, {"status": "draft"},
                      {"status": "published", "starts_at": timezone.now() + timedelta(days=1)},
                      {"starts_at": None, "expires_at": timezone.now()}):
            RedeemCode.objects.filter(pk=self.code.pk).update(**attrs)
            self.assertEqual(self.post(target=target).status_code, 409)
        RedeemCode.objects.filter(pk=self.code.pk).update(code="CHANGED")
        self.client.force_login(self.staff)
        page = self.client.get(self.inbox)
        self.assertContains(page, "TRIAL")
        self.assertContains(page, reverse("code_edit", args=[self.code.pk]))
        self.assertNotContains(page, "内部来源")
        self.assertEqual(Feedback.objects.count(), 1)

    def test_inbox_privacy_status_and_navigation(self):
        self.post(target=f"event:{self.event.pk}", message="<script>私密留言</script>\n第二行")
        item = Feedback.objects.get()
        status = reverse("set_handled", args=[item.pk]) + "?kind=correction"
        for path in (self.url, self.url + "api/v1/events", self.url + "api/v1/codes"):
            self.assertNotContains(self.client.get(path), "私密留言")
        self.assertEqual(self.client.get(self.inbox).status_code, 302)
        self.client.force_login(get_user_model().objects.create_user("viewer"))
        self.assertEqual(self.client.get(self.inbox).status_code, 302)
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(status).status_code, 405)
        self.assertEqual(self.client.post(status, {"handled": "1"}).status_code, 403)
        page = self.client.get(self.inbox)
        self.assertContains(page, "&lt;script&gt;私密留言&lt;/script&gt;")
        self.assertContains(page, reverse("edit", args=[self.event.pk]))
        self.assertIn("no-store", page["Cache-Control"])
        self.assertNotContains(self.client.get(self.inbox, {"kind": "message"}), "私密留言")
        codes = self.client.get(reverse("codes"))
        self.assertContains(codes, f'href="{reverse("board")}">排期工作台</a>')
        self.assertContains(codes, "1 条待处理")
        for value, state in (("1", "done"), ("0", "open")):
            result = self.client.post(status, {"handled": value},
                                      HTTP_X_CSRFTOKEN=self.client.cookies[settings.CSRF_COOKIE_NAME].value)
            self.assertRedirects(result, self.inbox + "?kind=correction")
            self.assertContains(self.client.get(self.inbox, {"state": state}), "私密留言")
            item.refresh_from_db()
            self.assertEqual(item.handled, value == "1")
