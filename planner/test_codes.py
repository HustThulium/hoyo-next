from datetime import datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import Game, RedeemCode


@override_settings(STATS_FILE=None)
class CodeTests(TestCase):
    now = datetime(2030, 12, 31, 12, tzinfo=ZoneInfo("Asia/Shanghai"))

    @classmethod
    def setUpTestData(cls):
        cls.game, cls.other = Game.objects.all()[:2]
        cls.admin = get_user_model().objects.create_superuser("maintainer")

    def make(self, code, **kwargs):
        return RedeemCode.objects.create(game=kwargs.pop("game", self.game), code=code,
                                         status=kwargs.pop("status", "published"), **kwargs)

    def page(self, at=None, **params):
        with patch("django.utils.timezone.now", return_value=at or self.now):
            return self.client.get(reverse("timeline"), params)

    def test_game_only_scope_and_visibility(self):
        self.make("DRAFT", status="draft")
        self.make("HIDDEN", status="withdrawn")
        self.make("LATER", starts_at=self.now + timedelta(minutes=3))
        self.make("EXPIRED", expires_at=self.now)
        self.assertNotContains(self.page(), 'class="redeem"')
        self.make("VALID", starts_at=self.now, reward="原石 ×100", restrictions="仅限国服",
                  source="内部来源")
        self.make("OTHER", game=self.other)
        page = self.page(game=self.game.pk, days="past", type="pool", tag="1", shared=0, official=1)
        self.assertEqual(page.context["count"], 0)
        self.assertContains(page, '<code>VALID</code>')
        self.assertContains(page, "原石 ×100 · 仅限国服")
        self.assertContains(page, "有效期未知")
        for value in ("DRAFT", "HIDDEN", "LATER", "EXPIRED", "OTHER", "内部来源"):
            self.assertNotContains(page, value)
        self.assertContains(self.page(game=[self.game.pk, self.other.pk]), "OTHER")
        self.assertNotContains(self.client.get("/hoyo_next/api/v1/events"), "VALID")

    def test_auto_refresh_before_start_warning_and_expiry(self):
        start = self.now + timedelta(minutes=2)
        end = self.now + timedelta(hours=24, minutes=5)
        self.make("TIMED", starts_at=start, expires_at=end)
        page = self.page()
        self.assertNotContains(page, 'class="redeem"')
        self.assertEqual(page.context["refresh_after"], 121)
        page = self.page(start)
        self.assertNotContains(page, "redeem-row soon")
        self.assertEqual(page.context["refresh_after"], 181)
        page = self.page(end - timedelta(hours=24))
        self.assertEqual(page.context["refresh_after"], 1)
        self.assertContains(page, "2031年<wbr>1月1日 12:05 到期")
        page = self.page(end - timedelta(seconds=60))
        self.assertContains(page, "redeem-row soon")
        self.assertEqual(page.context["refresh_after"], 61)
        self.assertNotContains(self.page(end), "TIMED")

    def test_sort_by_exclusive_expiry_then_newest_and_id(self):
        midnight = self.now + timedelta(hours=12)
        rows = [self.make("OLD"), self.make("NEW"), self.make("DAY", expires_at=midnight, date_only=True),
                self.make("CLOCK", expires_at=midnight), self.make("SOON", expires_at=midnight-timedelta(minutes=1))]
        for age, row in zip([4, 3, 1, 2, 5], rows):
            RedeemCode.objects.filter(pk=row.pk).update(created_at=self.now - timedelta(days=age))

        def order():
            return [row.code for row in self.page().context["codes"]]

        self.assertEqual(order(), ["SOON", "DAY", "CLOCK", "NEW", "OLD"])
        RedeemCode.objects.all().update(created_at=self.now)
        self.assertEqual(order(), ["SOON", "CLOCK", "DAY", "NEW", "OLD"])
        self.assertContains(self.page(), "今天到期")
        self.assertNotContains(self.page(midnight), "<code>DAY</code>")

    def test_staff_and_post_only(self):
        item = self.make("PRIVATE")
        url = reverse("code_status", args=[item.pk])
        for path in (reverse("codes"), reverse("code_new"), reverse("code_edit", args=[item.pk]), url):
            self.assertEqual(self.client.get(path).status_code, 302)
        self.client.force_login(get_user_model().objects.create_user("viewer"))
        self.assertEqual(self.client.post(url).status_code, 302)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(url).status_code, 405)
        protected = Client(enforce_csrf_checks=True)
        protected.force_login(self.admin)
        self.assertEqual(protected.post(url).status_code, 403)

    def submit(self, *codes, instance=None, **fields):
        self.client.force_login(self.admin)
        url = reverse("code_edit", args=[instance.pk]) if instance else reverse("code_new")
        data = {"game": self.game.pk, "status": "published", "codes-TOTAL_FORMS": len(codes),
                "codes-INITIAL_FORMS": int(instance is not None),
                "revision": instance.updated_at.isoformat() if instance else ""}
        data.update({f"codes-{i}-code": value for i, value in enumerate(codes)})
        return self.client.post(url, data | fields)

    def test_preview_defaults_by_game_on_beijing_creation_day(self):
        self.client.force_login(self.admin)
        with patch("planner.codes.timezone.localdate", return_value=self.now.date()):
            for game, start, day, end in [
                ("原神", "20:00", "2031-01-03", "12:00"),
                ("崩坏：星穹铁道", "19:30", "2031-01-03", "00:00"),
                ("绝区零", "19:30", "2031-01-02", "23:59:59"),
            ]:
                pk = Game.objects.get(name=game).pk
                response = self.client.get(reverse("code_new"), {"game": pk})
                initial = response.context["form"].initial
                self.assertEqual(initial, {"game": str(pk), "start_day": "2030-12-31",
                                           "start_clock": start, "end_day": day, "end_clock": end})
                self.assertContains(response, 'id="code-presets"')
            other = Game.objects.get(name="崩坏3")
            result = self.client.get(reverse("code_new"), {"game": other.pk})
            self.assertNotIn("start_day", result.context["form"].initial)

    def test_overnight_submission_changes_only_unmodified_presets(self):
        values = dict(start_day="2030-12-30", start_clock="20:00", end_day="2031-01-02",
                      end_clock="12:00", preset_day="2030-12-30")
        with patch("planner.codes.timezone.localdate", return_value=self.now.date()):
            self.submit("AUTO", "BATCH", **values)
            self.submit("CUSTOM", **(values | {"start_clock": "20:15"}))
            self.submit("CLEAR", start_day="", start_clock="", end_day="", end_clock="")
        for code in ("AUTO", "BATCH"):
            row = RedeemCode.objects.get(code=code)
            self.assertEqual(row.starts_at, self.now + timedelta(hours=8))
            self.assertEqual(row.expires_at, self.now + timedelta(days=3))
        custom = RedeemCode.objects.get(code="CUSTOM")
        self.assertEqual(custom.starts_at, self.now - timedelta(hours=15, minutes=45))
        self.assertEqual(custom.expires_at, self.now + timedelta(days=2))
        blank = RedeemCode.objects.get(code="CLEAR")
        self.assertIsNone(blank.starts_at)
        self.assertIsNone(blank.expires_at)
        edit = self.client.get(reverse("code_edit", args=[blank.pk]))
        self.assertNotContains(edit, "code-presets")
        self.assertIsNone(edit.context["form"]["start_day"].value())

    def test_second_precision_and_edited_defaults(self):
        zzz = Game.objects.get(name="绝区零")
        values = dict(game=zzz.pk, start_day="2030-12-29", start_clock="19:30",
                      end_day="2030-12-31", end_clock="23:59:59")
        self.submit("LAST", **values)
        item = RedeemCode.objects.get()
        edit = self.client.get(reverse("code_edit", args=[item.pk]))
        self.assertContains(edit, 'value="23:59:59"')
        self.assertNotContains(edit, "code-presets")
        self.submit("LAST", instance=item, **values)
        item.refresh_from_db()
        self.assertEqual(item.expires_at, self.now.replace(hour=23, minute=59, second=59))
        self.assertContains(self.page(item.expires_at - timedelta(seconds=1)), "23:59:59 到期")
        self.assertNotContains(self.page(item.expires_at), "<code>LAST</code>")

    def test_batch_and_date_precision(self):
        response = self.submit(" A ", "B", "", start_day="2030-12-31", end_day="2030-12-31",
                               source="来源", restrictions="限制", **{"codes-0-reward": "奖励甲"})
        self.assertRedirects(response, reverse("codes"))
        a, b = RedeemCode.objects.order_by("pk")
        self.assertEqual((a.code, a.reward, b.reward, b.source), ("A", "奖励甲", "", "来源"))
        self.assertEqual(a.starts_at, self.now - timedelta(hours=12))
        self.assertEqual(b.expires_at, self.now + timedelta(hours=12))
        self.assertTrue(a.date_only)
        edit = self.client.get(reverse("code_edit", args=[a.pk]))
        self.assertContains(edit, 'value="2030-12-31"', count=2)
        self.assertIsNone(edit.context["form"]["end_clock"].value())
        self.submit("A", instance=a, end_day="2031-01-01", end_clock="00:00")
        a.refresh_from_db()
        self.assertEqual(a.expires_at, b.expires_at)
        self.assertFalse(a.date_only)

    def test_validation_and_atomic_duplicates(self):
        self.make("TAKEN")
        for fields in ({"start_clock": "10:00"}, {"end_clock": "00:00"}, {"game": ""},
                       {"start_day": "2030-01-01", "end_day": "2030-01-01", "end_clock": "00:00"}):
            self.assertContains(self.submit("A", **fields), "errorlist")
        for codes in (("A", "TAKEN"), ("A", " A "), ("A", "B B"), ("",)):
            self.assertContains(self.submit(*codes), "errorlist")
        self.assertEqual(RedeemCode.objects.count(), 1)
        self.assertRedirects(self.submit("TAKEN", game=self.other.pk), reverse("codes"))

    def test_copy_identity_and_stale_edit(self):
        item = self.make("ORIGINAL")
        original = item.copy_key
        created = item.created_at
        self.assertRedirects(self.submit("ORIGINAL", instance=item, **{"codes-0-reward": "新奖励"}),
                             reverse("codes"))
        self.assertContains(self.submit("STALE", instance=item), "已被修改")
        item.refresh_from_db()
        self.assertEqual(item.copy_key, original)
        self.assertEqual(item.reward, "新奖励")
        self.submit("CHANGED", instance=item)
        item.refresh_from_db()
        self.assertNotEqual(item.copy_key, original)
        self.assertEqual(item.created_at, created)
        self.assertContains(self.page(), item.copy_key.hex)

    def test_status_toggle_and_filters(self):
        self.client.force_login(self.admin)
        item = self.make("DRAFT", status="draft")
        self.make("OTHER", game=self.other)
        self.make("PENDING", starts_at=timezone.now() + timedelta(hours=1))
        self.make("DONE", expires_at=timezone.now())
        url = reverse("code_status", args=[item.pk])
        data = {"revision": item.updated_at.isoformat()}
        self.assertRedirects(self.client.post(url, data), reverse("codes"))
        self.client.post(url, data)
        self.assertContains(self.client.get(reverse("timeline")), "DRAFT")
        for phase, expected in (("active", "DRAFT"), ("pending", "PENDING"), ("expired", "DONE")):
            page = self.client.get(reverse("codes"), {"game": self.game.pk, "phase": phase})
            self.assertEqual([r.code for r in page.context["page"]], [expected])
        item.refresh_from_db()
        self.client.post(url, {"revision": item.updated_at.isoformat()})
        self.assertNotContains(self.client.get(reverse("timeline")), "DRAFT")
