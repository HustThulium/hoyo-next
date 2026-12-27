import json
from datetime import date, datetime, time, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse

from . import history, schedule
from .models import ChangeBatch, End, Event, Game, Kind, Tag
from .views import expiration_time, snapshot

BASE = date(2036, 12, 16)


@override_settings(STATS_FILE=None)
class PlannerTests(TestCase):
    def setUp(self):
        self.game = Game.objects.first()
        self.board = reverse("board")
        self.client.force_login(get_user_model().objects.create_superuser("tester"))
        self.other = Kind.objects.get(code="other")
        self.new = reverse("work", args=["new"])
        self.new_data = {
            "title": "活动", "kind": self.other.pk, "day": str(BASE), "count": "1", "interval": "7",
            "end_mode": "manual", "tags": "周年庆，联动,周年庆", "characters": "甲、乙",
        }

    def save(self, url, data, expected=None):
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["form"].errors)
        if expected is not None:
            self.assertEqual(len(response.context["changes"]), expected)
        result = self.client.post(url, dict(data, confirm=response.context["token"]))
        self.assertEqual(result.status_code, 302, result.content[:200])
        return response

    def versions(self):
        schedule.releases(self.game, None, [
            (f"7.{3+i}", BASE+timedelta(weeks=6*i)) for i in range(3)
        ], None)
        return list(Event.objects.order_by("day"))

    def edit(self, e, **kwargs):
        e.refresh_from_db()
        url = reverse("edit", args=[e.pk])
        form = self.client.get(url).context["form"]
        data = {}
        for key, value in form.initial.items():
            if value is True:
                data[key] = "on"
            elif value is not None and value is not False:
                data[key] = str(getattr(value, "pk", value))
        data.update(kwargs)
        return self.save(url, data)

    def test_login_and_configuration(self):
        self.assertContains(self.client.get(self.board), "星布谷地")
        self.assertEqual(self.client.get(reverse("admin:app_list", args=["planner"])).status_code, 200)
        self.client.logout()
        self.assertEqual(self.client.get(self.board).status_code, 302)
        self.assertEqual(self.client.post(self.new, self.new_data).status_code, 302)
        self.assertEqual(self.client.get(reverse("setup")).status_code, 302)

    def test_confirmed_auto_finish_preview_edit_and_undo(self):
        a, b, c = self.versions()
        self.assertEqual(self.status([a], official=True).status_code, 200)
        a.refresh_from_db()
        self.assertTrue(a.locked)
        self.assertFalse(a.end_locked)
        self.assertTrue(a.follows_release)
        self.assertContains(self.client.get(reverse("edit", args=[a.pk])), "草稿，前台显示待定")
        preview = self.edit(b, clock="09:30")
        self.assertContains(preview, "结束联动：2037-01-27 → 2037-01-27 09:30")
        self.assertContains(self.client.get(self.board), "至 2037-01-27 09:30")
        history.undo(ChangeBatch.objects.latest("pk"), history.capture())
        self.assertNotContains(self.client.get(self.board), "至 2037-01-27 09:30")
        self.edit(a, end_mode="manual", end_day="2037-01-25", end_clock="17:00")
        self.edit(b, clock="11:00")
        self.assertContains(self.client.get(self.board), "至 2037-01-25 17:00")
        self.edit(a, end_day="")
        self.assertContains(self.client.get(self.board), "至 2037-01-27 11:00")
        schedule.move_to_bin(b)
        self.assertContains(self.client.get(self.board), "截止关联 7.5")
        schedule.restore_from_bin(b)
        self.assertContains(self.client.get(self.board), "至 2037-01-27 11:00")

    def test_plan_five_and_extend(self):
        data = dict(version="7.3", count=5, weeks=6, day=BASE)
        for i in range(1,6):
            data[f"label_{i}"] = f"7.{i+3}"
            data[f"date_{i}"] = BASE+timedelta(weeks=6*i)
        url = reverse("work", args=["versions"])
        self.save(url, data, 6)
        self.assertEqual(Event.objects.count(), 6)
        self.assertContains(self.client.post(url, data), "已存在")
        last = Event.objects.order_by("day").last()
        self.save(url, dict(anchor=last.pk, count=1, weeks=6, label_1="8.0",
                            date_1=last.day+timedelta(weeks=6)), 1)
        self.assertEqual(Event.objects.get(version="8.0").source_id, last.pk)

    def test_batch_generate_retries_and_missing_end(self):
        a, b, c = self.versions()
        url = reverse("work", args=["generate"])
        rules = list(self.game.rule_set.order_by("id").values_list("pk", flat=True))
        self.save(url, dict(selected=[a.pk,b.pk,c.pk], rules=rules[:2]), 6)
        payload = dict(selected=[a.pk,b.pk,c.pk], rules=rules)
        preview = self.save(url, payload, 6)
        self.assertContains(preview, "结束待定")
        self.assertEqual(len(self.client.post(url, payload).context["changes"]), 0)
        last_pool = c.children.get(rule_id=rules[-1])
        self.assertIsNone(last_pool.end_day)
        self.save(reverse("work", args=["versions"]), dict(anchor=c.pk, count=1, weeks=6,
                  label_1="8.0", date_1=c.day+timedelta(weeks=6)))
        last_pool.refresh_from_db()
        self.assertEqual(last_pool.end_day, c.day+timedelta(days=41))

    def test_generate_overwrite_opt_in_mixed_batch_retry_and_undo(self):
        a, b, c = self.versions()
        rule = self.game.rule_set.get(name="上半卡池")
        schedule.generate([a, b], self.game.rule_set.all())
        schedule.recalculate(self.game, {})
        pool = a.children.get(rule=rule)
        pool.title = "特别卡池"
        pool.characters, pool.note, pool.link = ["甲"], "保留", "https://example.com/"
        pool.official = pool.published = True  # Confirmed, then manually unlocked.
        pool.save()
        schedule.set_tags(pool, ["周年庆"])
        before = history.capture()
        rule.name, rule.kind = "改名后", self.other
        rule.offset, rule.clock = 2, time(9, 30)
        rule.end_mode, rule.end_offset, rule.end_clock = End.START, 14, time(18)
        rule.save()
        url = reverse("work", args=["generate"])
        data = dict(selected=[a.pk, c.pk], rules=[rule.pk])
        self.assertFalse(self.client.get(url).context["form"]["overwrite"].value())
        default = self.client.post(url, data)
        self.assertContains(default, "新增 1 条 · 覆盖 0 条 · 跳过 1 条")
        data["overwrite"] = "on"
        preview = self.client.post(url, data)
        self.assertContains(preview, "新增 1 条 · 覆盖 1 条 · 跳过 0 条")
        self.assertContains(preview, "开始偏移 +0 天 → +2 天")
        self.assertContains(preview, "原定 2036-12-16 11:00 至 2037-01-06 14:59")
        self.assertEqual(history.capture(), before)
        self.assertEqual(self.client.post(url, dict(data, confirm=preview.context["token"])).status_code, 302)
        pool.refresh_from_db()
        self.assertEqual((pool.day, pool.clock), (BASE + timedelta(days=2), time(9, 30)))
        self.assertEqual((pool.end_day, pool.end_clock), (BASE + timedelta(days=16), time(18)))
        self.assertEqual((pool.offset, pool.end_mode, pool.end_offset), (2, End.START, 14))
        created = c.children.get(rule=rule)
        self.assertEqual((created.title, created.kind), ("7.5 改名后", self.other))
        batch = ChangeBatch.objects.get()
        self.assertEqual(set(batch.after), {str(pool.pk), str(created.pk)})
        for field in ("title", "kind_id", "tags", "characters", "link", "note", "published", "official",
                      "locked", "end_locked", "source_id", "rule_id"):
            self.assertEqual(batch.before[str(pool.pk)][field], batch.after[str(pool.pk)][field])
        self.assertContains(self.client.post(url, data), "没有需要保存的变更")
        self.assertEqual(Event.objects.get(pk=pool.pk).updated_at, pool.updated_at)
        self.undo_batch(batch)
        self.assertEqual(history.capture(Event.objects.all()), before)

    def test_generate_overwrite_partial_locks_and_cancelled(self):
        a, b, c = self.versions()
        rule = self.game.rule_set.get(name="上半卡池")
        cancelled = self.game.rule_set.get(name="版本前瞻")
        schedule.generate([a, b, c], [rule, cancelled])
        schedule.recalculate(self.game, {})
        a.children.filter(rule=rule).update(locked=True)
        b.children.filter(rule=rule).update(end_locked=True)
        c.children.filter(rule=rule).update(locked=True, end_locked=True)
        Event.objects.filter(rule=cancelled).update(cancelled=True)
        cancelled.offset = -8
        cancelled.save()
        rule.offset, rule.clock = 3, None
        rule.end_mode, rule.end_offset, rule.end_clock = End.START, 10, time(16)
        rule.save()
        data = dict(selected=[a.pk, b.pk, c.pk], rules=[rule.pk, cancelled.pk], overwrite="on")
        preview = self.save(reverse("work", args=["generate"]), data, 2)
        self.assertContains(preview, "开始已锁定")
        self.assertContains(preview, "结束已锁定")
        self.assertContains(preview, "已取消，跳过", count=3)
        first, second, last = Event.objects.filter(rule=rule).order_by("day")
        self.assertEqual((first.day, first.offset, first.clock), (a.day, 0, time(11)))
        self.assertEqual((first.end_day, first.end_clock), (a.day + timedelta(days=10), time(16)))
        self.assertEqual((second.day, second.offset, second.clock), (b.day + timedelta(days=3), 3, None))
        self.assertEqual((second.end_mode, second.end_offset, second.end_day, second.end_clock),
                         (End.RELEASE, 21, b.day + timedelta(days=21), time(14, 59)))
        self.assertTrue(last.locked and last.end_locked)
        self.assertEqual(Event.objects.filter(rule=cancelled, cancelled=True, offset=-12).count(), 3)

    def test_generate_overwrite_elapsed_start_future_end(self):
        a, b, _ = self.versions()
        rule = self.game.rule_set.get(name="下半卡池")
        schedule.generate([a, b], [rule])
        schedule.recalculate(self.game, {})
        rule.offset, rule.clock = 23, time(12)
        rule.end_offset, rule.end_clock = -2, time(14)
        rule.save()
        data = dict(selected=[a.pk, b.pk], rules=[rule.pk], overwrite="on")
        moment = datetime.combine(b.day + timedelta(days=21), time(19), ZoneInfo("Asia/Shanghai"))
        with patch("planner.schedule.timezone.localtime", return_value=moment):
            preview = self.save(reverse("work", args=["generate"]), data, 1)
        self.assertContains(preview, "开始已发生")
        self.assertContains(preview, "结束已发生")
        first, second = Event.objects.filter(rule=rule).order_by("day")
        self.assertEqual((first.end_offset, first.end_clock), (-1, time(15)))
        self.assertEqual((second.offset, second.clock), (21, time(18)))
        self.assertEqual((second.end_offset, second.end_clock), (-2, time(14)))

    def test_generate_overwrite_same_dates_pending_and_manual_end(self):
        a, b, c = self.versions()
        rule = self.game.rule_set.get(name="上半卡池")
        schedule.generate([a, c], [rule])
        schedule.recalculate(self.game, {})
        url = reverse("work", args=["generate"])
        data = dict(selected=[a.pk, c.pk], rules=[rule.pk], overwrite="on")
        rule.end_mode, rule.end_offset = End.NEXT, -21
        rule.save()
        preview = self.save(url, data, 2)
        self.assertContains(preview, "结束依据 相对本版本更新 → 相对下一版更新", count=2)
        self.assertEqual(a.children.get(rule=rule).end_day, b.day - timedelta(days=21))
        self.assertIsNone(c.children.get(rule=rule).end_day)
        rule.end_clock = time(16)
        rule.save()
        self.assertContains(self.save(url, data, 2), "结束时刻 14:59 → 16:00")
        self.edit(a, duration=35)
        self.assertEqual(a.children.get(rule=rule).end_day, BASE + timedelta(days=14))
        rule.end_mode, rule.end_offset, rule.end_clock = End.MANUAL, 0, None
        rule.save()
        self.assertContains(self.save(url, data, 2), "将清除原截止时间", count=1)
        self.assertFalse(Event.objects.filter(rule=rule, end_day__isnull=False).exists())

    def test_generate_overwrite_stale_preview_and_invalid_batch_roll_back(self):
        a, b, _ = self.versions()
        rule = self.game.rule_set.get(name="上半卡池")
        schedule.generate([a, b], [rule])
        schedule.recalculate(self.game, {})
        b.children.filter(rule=rule).update(end_locked=True)
        before = history.capture()
        url = reverse("work", args=["generate"])
        data = dict(selected=[a.pk, b.pk], rules=[rule.pk], overwrite="on")
        rule.offset = 5
        rule.save()
        token = self.client.post(url, data).context["token"]
        self.assertContains(self.client.post(url, dict(data, overwrite="", confirm=token)), "重新预览")
        rule.offset = 6
        rule.save()
        self.assertContains(self.client.post(url, dict(data, confirm=token)), "重新预览")
        rule.offset, rule.end_offset = 22, 30
        rule.save()
        self.assertContains(self.client.post(url, data), "结束时间早于开始时间")
        self.assertEqual(history.capture(), before)
        self.assertFalse(ChangeBatch.objects.exists())

    def test_generate_overwrite_only_active_slot_and_current_game(self):
        a, b, _ = self.versions()
        rule = self.game.rule_set.get(name="版本前瞻")
        schedule.generate([a], [rule])
        archived = a.children.get(rule=rule)
        schedule.move_to_bin(archived)
        rule.offset = -10
        rule.save()
        url = reverse("work", args=["generate"])
        data = dict(selected=[a.pk], rules=[rule.pk], overwrite="on")
        other_rule = Game.objects.last().rule_set.first()
        self.assertTrue(self.client.post(url, dict(data, rules=[other_rule.pk])).context["form"].errors)
        self.assertTrue(self.client.post(url, dict(data, selected=[archived.pk])).context["form"].errors)
        self.save(url, data, 1)
        current = a.children.get(rule=rule)
        self.assertNotEqual(archived.pk, current.pk)
        rule.offset = -9
        rule.save()
        self.save(url, data, 1)
        self.assertEqual(a.children.get(rule=rule).offset, -9)
        self.assertEqual(Event.all_objects.get(pk=archived.pk).offset, -12)
        self.assertFalse(b.children.filter(rule=rule).exists())

    def test_short_cycle_cross_year_independent_pool(self):
        a,b,c = self.versions()
        schedule.generate([a,b], self.game.rule_set.all())
        schedule.recalculate(self.game, {})
        pool = a.children.get(rule__name="下半卡池")
        self.edit(a, duration=35)
        self.assertEqual(Event.objects.get(pk=c.pk).day, BASE+timedelta(days=77))
        self.assertEqual(Event.objects.get(pk=b.pk).day, BASE+timedelta(days=35))
        self.assertEqual(b.children.get(rule__name="版本前瞻").day, BASE+timedelta(days=23))
        pool.refresh_from_db()
        self.assertEqual(pool.day, BASE+timedelta(days=21))
        self.assertEqual(pool.end_day, BASE+timedelta(days=34))
        self.edit(b,duration=49)
        self.assertEqual(Event.objects.get(pk=c.pk).day,BASE+timedelta(days=84))

    def test_official_lock_manual_unlock_and_tags(self):
        a,b,c = self.versions()
        self.edit(b,official="on")
        preview = self.edit(a,duration=35)
        self.assertContains(preview, "已锁定")
        self.assertEqual(Event.objects.get(pk=c.pk).day,c.day)
        self.edit(b,locked="")
        self.edit(b,tags="周年庆")
        b.refresh_from_db()
        self.assertTrue(b.official)
        self.assertFalse(b.locked)
        self.assertEqual(b.day,BASE+timedelta(days=35))
        self.edit(a,duration=42)
        b.refresh_from_db()
        self.assertEqual(b.day,BASE+timedelta(days=42))
        self.assertEqual(b.tags.get().name,"周年庆")

    def test_manual_offset_and_fixed_prediction(self):
        a,b,c = self.versions()
        schedule.generate([b], [self.game.rule_set.get(name="版本前瞻")])
        show = b.children.get(rule__isnull=False)
        self.edit(show,day=b.day-timedelta(days=13),locked="on")
        self.edit(a,duration=35)
        show.refresh_from_db()
        self.assertFalse(show.official)
        self.assertEqual(show.day,BASE+timedelta(days=29))
        self.edit(show,locked="")
        show.refresh_from_db()
        self.assertEqual(show.day,BASE+timedelta(days=22))

    def test_repeat_chain_and_single_exception(self):
        self.save(self.new,dict(self.new_data,count=3),3)
        a,b,c = Event.objects.order_by("day")
        self.edit(a,day=BASE+timedelta(days=2))
        b.refresh_from_db()
        self.assertEqual(b.day,BASE+timedelta(days=9))
        self.edit(b,day=BASE+timedelta(days=10),single="on")
        c.refresh_from_db()
        self.assertEqual(c.day,BASE+timedelta(days=16))
        self.assertEqual(c.characters,["甲","乙"])
        self.assertEqual(c.tags.count(),2)

    def test_rejected_dates_rollback(self):
        a,b,c = self.versions()
        schedule.generate([a], [self.game.rule_set.get(name="下半卡池")])
        schedule.recalculate(self.game,{})
        url = reverse("edit",args=[a.pk])
        bad = dict(title=a.title, version=a.version, duration=14, day=a.day, end_mode="manual",tags="勿保存")
        self.assertContains(self.client.post(url,bad),"结束时间早于")
        self.assertFalse(Tag.objects.exists())
        self.assertEqual(Event.objects.get(pk=b.pk).offset,42)

    def test_preview_isolated_and_stale(self):
        view = self.client.post(self.new,self.new_data)
        self.assertFalse(Event.objects.exists())
        self.assertFalse(Tag.objects.exists())
        token = view.context["token"]
        self.assertContains(self.client.post(self.new,dict(self.new_data,confirm=token,title="改")), "重新预览")
        self.save(self.new,self.new_data)
        self.assertContains(self.client.post(self.new,dict(self.new_data,confirm=token)), "重新预览")
        self.assertEqual(Event.objects.count(),1)

    def test_cancel_preserves_identity(self):
        self.save(self.new,self.new_data)
        event = Event.objects.get()
        url = reverse("cancel",args=[event.pk])
        for status in (True,False):
            self.save(url,{})
            event.refresh_from_db()
            self.assertEqual(event.cancelled,status)

    def test_cycle_rejected(self):
        a,b,c = self.versions()
        a.source = c
        a.save()
        with self.assertRaisesMessage(ValidationError,"循环依赖"):
            schedule.recalculate(self.game, snapshot(self.game))

    def test_same_day_inverted_times(self):
        data = dict(self.new_data,clock="20:00",end_day=BASE,end_clock="18:00")
        self.assertContains(self.client.post(self.new,data),"结束时间早于")
        self.assertFalse(Event.objects.exists())

    def test_lock_only_start_and_adjust_end(self):
        a, b, _ = self.versions()
        schedule.generate([a], [self.game.rule_set.get(name="下半卡池")])
        schedule.recalculate(self.game, {})
        pool = a.children.get(rule__isnull=False)
        self.edit(pool, official="on")
        self.edit(pool, end_locked="")
        self.edit(a, duration=35)
        pool.refresh_from_db()
        self.assertTrue(pool.locked)
        self.assertFalse(pool.end_locked)
        self.assertEqual(pool.end_day, BASE + timedelta(days=34))

    def test_elapsed_start_future_end(self):
        a, b, c = self.versions()
        schedule.generate([a], [self.game.rule_set.get(name="下半卡池")])
        schedule.recalculate(self.game, {})
        pool = a.children.get(rule__isnull=False)
        moment = datetime(2037, 1, 10, tzinfo=ZoneInfo("Asia/Shanghai"))
        with patch("planner.schedule.timezone.localtime", return_value=moment):
            self.edit(a, day=BASE + timedelta(days=1))
        pool.refresh_from_db()
        self.assertEqual(pool.day, BASE + timedelta(days=21))
        self.assertEqual(pool.end_day, BASE + timedelta(days=42))

    def test_renaming_and_editing_release_interval(self):
        a, b, c = self.versions()
        schedule.generate([b], [self.game.rule_set.get(name="版本前瞻")])
        self.edit(b, version="8.0", day=BASE + timedelta(days=35))
        b.refresh_from_db()
        self.assertEqual(b.offset, 35)
        self.assertEqual(b.title, "8.0 版本更新")
        self.assertEqual(b.children.get(rule__isnull=False).title, "8.0 版本前瞻")
        self.assertEqual(Event.objects.get(pk=c.pk).day, BASE + timedelta(days=77))

    def test_cancelled_rule_cannot_respawn(self):
        a, b, c = self.versions()
        rule = self.game.rule_set.get(name="新角色立绘")
        schedule.generate([b], [rule])
        event = b.children.get(rule=rule)
        self.save(reverse("cancel", args=[event.pk]), {})
        self.assertTrue(schedule.generate([b], [rule]))
        self.assertTrue(b.children.get(rule=rule).cancelled)

    def test_staff_setup_is_one_time(self):
        self.client.logout()
        with patch.dict("os.environ", {"HOYO_SETUP": "1"}):
            response = self.client.get(reverse("setup"))
            self.assertRedirects(response, self.board, fetch_redirect_response=False)

    def status(self, events, **changes):
        return self.client.post(reverse("status", args=[self.game.pk]), {
            "revisions": {str(e.pk): e.updated_at.isoformat() for e in events},
            "changes": changes,
        }, content_type="application/json")

    def test_published_preview_follows_unpublished_release(self):
        a, b, _ = self.versions()
        schedule.generate([b], [self.game.rule_set.get(name="版本前瞻")])
        preview = b.children.get(rule__isnull=False)
        public = self.client_class()
        url = reverse("timeline") + "?days=all"
        self.assertNotContains(public.get(url), preview.title)
        self.assertEqual(self.status([preview], published=True).status_code, 200)
        page = public.get(url)
        self.assertContains(page, preview.title)
        self.assertNotContains(page, b.title)
        self.assertEqual(page.context["days"][0]["date"], BASE + timedelta(days=30))
        self.edit(a, duration=35)
        self.assertEqual(public.get(url).context["days"][0]["date"], BASE + timedelta(days=23))
        preview.refresh_from_db()
        self.assertEqual(self.status([preview], published=False).status_code, 200)
        self.assertNotContains(public.get(url), preview.title)

    def undo_batch(self, batch=None):
        batch = batch or ChangeBatch.objects.latest("pk")
        url = reverse("batch_detail", args=[batch.pk])
        preview = self.client.get(url)
        self.assertFalse(preview.context.get("blocked"), preview.context.get("blocked"))
        self.assertFalse(ChangeBatch.objects.filter(undo_of=batch).exists())
        result = self.client.post(url, {"confirm": preview.context["token"]})
        self.assertRedirects(result, reverse("journal"))
        self.assertTrue(ChangeBatch.objects.filter(undo_of=batch).exists())
        self.assertNotIn("token", self.client.get(url).context)

    def selection(self, rows):
        return json.dumps({str(e.pk): e.updated_at.isoformat() for e in rows})

    def test_undo_schedule_keeps_newer_independent_changes(self):
        a,b,c = self.versions()
        schedule.generate([a,b,c], self.game.rule_set.all())
        schedule.recalculate(self.game, {})
        dates = list(Event.objects.order_by("pk").values_list("day","end_day","offset"))
        self.edit(a, duration=35)
        batch = ChangeBatch.objects.get()
        self.assertGreater(len(batch.after), 5)
        self.save(self.new, self.new_data)
        self.undo_batch(batch)
        self.assertEqual(list(Event.objects.order_by("pk").values_list("day","end_day","offset"))[:15], dates)
        self.assertTrue(Event.objects.filter(title="活动").exists())

    def test_history_preview_noop_revision_and_conflict(self):
        a,b,c = self.versions()
        self.client.post(self.new, self.new_data)
        self.status([a],published=False)
        self.assertFalse(ChangeBatch.objects.exists())
        self.status([a,b],published=True,official=True)
        batch = ChangeBatch.objects.get()
        url = reverse("batch_detail", args=[batch.pk])
        token = self.client.get(url).context["token"]
        self.client.post(url, {"confirm":"bad"})
        self.assertEqual(Event.objects.filter(published=True).count(), 2)
        self.edit(b,note="保留新修改")
        self.assertContains(self.client.post(url, {"confirm":token}),"后续修改")
        self.assertEqual(Event.objects.filter(published=True).count(), 2)
        self.undo_batch()
        self.undo_batch(batch)
        self.assertFalse(Event.objects.filter(locked=True).exists())
        self.assertFalse(Event.objects.filter(published=True).exists())
        self.client.logout()
        self.assertEqual(self.client.get(url).status_code,302)
        self.assertEqual(self.client.get(reverse("journal")).status_code,302)

    def test_undo_new_series_and_shared_copy(self):
        self.save(self.new+"?game=shared",dict(self.new_data,count=3,official="on",published="on"))
        batch = ChangeBatch.objects.get()
        first = Event.objects.first()
        url = reverse("copy",args=[first.pk])
        form = self.client.get(url).context["form"]
        self.assertIn("副本",form.initial["title"])
        self.assertFalse(form.initial.get("published"))
        self.save(url,dict(self.new_data,title="独立假日"))
        new = Event.objects.get(title="独立假日")
        self.assertIsNone(new.game_id)
        self.assertFalse(new.series or new.source_id or new.official or new.locked or new.published)
        self.undo_batch(batch)
        self.assertEqual(Event.objects.count(),1)
        self.assertEqual(Event.all_objects.count(),4)

    def test_undo_extend_blocked_by_new_dependents(self):
        a,b,c = self.versions()
        self.assertEqual(self.client.get(reverse("copy",args=[c.pk])).status_code,404)
        self.save(reverse("extend",args=[c.pk]),dict(version="7.6",day=BASE+timedelta(days=126)))
        batch = ChangeBatch.objects.get()
        new = Event.objects.get(version="7.6")
        schedule.generate([new],[self.game.rule_set.first()])
        self.assertContains(self.client.get(reverse("batch_detail",args=[batch.pk])),"关联排期已有变化")
        self.assertEqual(Event.objects.count(),5)

    def test_undo_trash_restore_and_reused_slot(self):
        a,b,c = self.versions()
        schedule.generate([a,b,c], self.game.rule_set.all())
        schedule.recalculate(self.game,{})
        self.recycle("trash",b)
        deleted = ChangeBatch.objects.get()
        self.recycle("restore",b)
        self.undo_batch()
        self.assertEqual(schedule.next_release(a),c)
        self.undo_batch(deleted)
        self.assertEqual(schedule.next_release(a),b)
        self.assertEqual(Event.objects.count(),15)
        child = a.children.get(rule=self.game.rule_set.first())
        self.recycle("trash",child)
        schedule.generate([a],[self.game.rule_set.first()])
        result = self.client.get(reverse("batch_detail",args=[ChangeBatch.objects.latest("pk").pk]))
        self.assertTrue(result.context["blocked"])

    def test_merge_across_scopes_and_undo_with_bin(self):
        self.save(self.new, self.new_data)
        event = Event.objects.get()
        self.save(self.new+"?game=shared",dict(self.new_data,tags="联动"))
        self.recycle("trash",event)
        source, target = Tag.objects.get(name="联动"), Tag.objects.get(name="周年庆")
        url = reverse("work",args=["merge"])
        self.save(url,dict(source_tag=source.pk,target_tag=target.pk),2)
        self.assertFalse(Tag.objects.filter(pk=source.pk).exists())
        self.assertEqual(Event.all_objects.filter(tags=target).count(),2)
        self.undo_batch()
        self.assertEqual(Event.all_objects.filter(tags=source).count(),2)
        self.assertEqual(Event.all_objects.filter(tags=target).count(),1)

    def test_bulk_shift_parent_and_children_once(self):
        a,b,c = self.versions()
        schedule.generate([b],self.game.rule_set.all())
        schedule.recalculate(self.game,{})
        rows = list(Event.objects.all())
        url = reverse("work",args=["bulk"])
        selection = self.selection(rows)
        resp = self.client.post(url,{"selection":selection,"open":"1"})
        self.assertContains(resp,"已选 7 条")
        self.save(url,dict(selection=selection,shift=2,add="标签,纪念",link="https://example.org/"),7)
        for old in rows:
            new = Event.objects.get(pk=old.pk)
            self.assertEqual(new.day,old.day+timedelta(days=2))
            self.assertEqual(new.offset,old.offset)
            self.assertEqual(new.tags.count(),2)
        self.assertEqual(self.client.post(url,dict(selection=selection,shift=-1)).status_code,302)
        self.undo_batch()
        self.assertEqual(Event.objects.get(pk=c.pk).day,c.day)
        self.assertFalse(Event.objects.filter(tags__isnull=False).exists())

    def test_bulk_protects_locked_and_cross_scope(self):
        a,b,c = self.versions()
        self.status([b],official=True)
        b.refresh_from_db()
        url = reverse("work",args=["bulk"])
        data = dict(selection=self.selection([a,b]),shift=-2)
        self.assertContains(self.client.post(url,data),"已锁定或已发生")
        self.assertEqual(Event.objects.get(pk=a.pk).day,a.day)
        self.assertEqual(self.client.post(url+"?game=shared",data).status_code,302)
        self.save(url,dict(selection=data["selection"],add="同一标签"),2)
        self.assertEqual(Event.objects.filter(tags__name="同一标签").count(),2)

    def test_reminders_ignore_cancelled_past_and_confirmed(self):
        a,b,c = self.versions()
        current = datetime.combine(BASE,time(10),tzinfo=ZoneInfo("Asia/Shanghai"))
        with patch("planner.views.now", return_value=current):
            self.assertEqual(self.client.get(self.board).context["pending"],[a])
            self.assertFalse(self.client.get(self.board).context["short_schedule"])
            self.status([a],official=True)
            Event.objects.filter(pk__in=[b.pk,c.pk]).update(cancelled=True)
            page = self.client.get(self.board)
            self.assertEqual(page.context["pending"],[])
            self.assertTrue(page.context["short_schedule"])

    def test_board_groups_by_release_not_calendar_or_release_chain(self):
        a, b, c = self.versions()
        schedule.generate([a, b], self.game.rule_set.all())
        groups = self.client.get(self.board).context["groups"]
        self.assertEqual([g["head"] for g in groups], [a,b,c])
        self.assertEqual([g["count"] for g in groups], [4,4,0])
        for group in groups[:2]:
            head, *linked = group["rows"]
            self.assertEqual(head, group["head"])
            self.assertTrue(all(e.source_id == head.pk for e in linked))
            self.assertLess(linked[0].day, head.day)
            self.assertEqual(linked[-1].next_release.source_id, head.pk)

    def test_series_group_and_independent_event(self):
        self.save(self.new, dict(self.new_data, count=3))
        self.save(self.new, self.new_data)
        groups = self.client.get(self.board).context["groups"]
        self.assertEqual([g["count"] for g in groups], [2, 0])
        self.assertEqual([e.position for e in groups[0]["rows"]], [0,1,2])

    def test_status_does_not_adjust_dates_or_relock(self):
        a, b, c = self.versions()
        schedule.generate([a], [self.game.rule_set.get(name="下半卡池")])
        schedule.recalculate(self.game, {})
        pool = a.children.get(rule__isnull=False)
        b.refresh_from_db()
        dates = (pool.day, pool.end_day)
        response = self.status([pool, b], official=True, published=True)
        self.assertEqual(response.status_code, 200)
        pool.refresh_from_db()
        self.assertTrue(pool.official and pool.published and pool.locked and pool.end_locked)
        self.assertEqual((pool.day, pool.end_day), dates)
        self.assertFalse(Event.objects.get(pk=a.pk).official)
        self.edit(pool, locked="", end_locked="")
        pool.refresh_from_db()
        self.assertEqual(self.status([pool], official=True, published=False).status_code, 200)
        pool.refresh_from_db()
        self.assertFalse(pool.locked or pool.end_locked or pool.published)
        self.assertTrue(pool.official)
        b.refresh_from_db()
        self.status([b], official=False)
        b.refresh_from_db()
        self.assertTrue(b.locked and b.published)
        self.assertFalse(b.official)

    def test_status_rejects_stale_partial_and_cross_game_batches(self):
        a, b, c = self.versions()
        self.status([b], published=True)
        self.assertEqual(self.status([a,b], official=True).status_code, 409)
        b.refresh_from_db()
        b.cancelled = True
        b.save()
        self.assertEqual(self.status([a,b], official=True).status_code, 409)
        other = Game.objects.last()
        schedule.releases(other, None, [("1.0", BASE)], None)
        self.assertEqual(self.status([a, other.event_set.get()], published=True).status_code, 409)
        a.refresh_from_db()
        self.assertFalse(a.official or a.published or a.locked)

    def test_status_requires_staff_post_and_boolean_fields(self):
        a, b, c = self.versions()
        self.assertEqual(self.client.get(reverse("status", args=[self.game.pk])).status_code, 405)
        for changes in ({"locked":True}, {"published":"false"}, {}):
            self.assertEqual(self.status([a], **changes).status_code, 400)
        self.client.logout()
        self.assertEqual(self.status([a], official=True).status_code, 302)
        self.assertFalse(Event.objects.get(pk=a.pk).official)

    def test_extend_inherits_active_relative_rules_not_content(self):
        from datetime import time

        a, b, c = self.versions()
        self.edit(b, duration=35)
        self.edit(c, clock="06:00", official="on", published="on", tags="周年庆")
        c.refresh_from_db()
        schedule.generate([c], self.game.rule_set.all())
        schedule.recalculate(self.game, {})
        show = c.children.get(rule__name="版本前瞻")
        self.edit(show, day=c.day-timedelta(days=13), clock="19:30", tags="周年庆",
                  characters="甲、乙", note="本次特别节目", official="on", published="on")
        c.children.filter(rule__name="新角色立绘").update(cancelled=True)
        url = reverse("extend", args=[c.pk])
        response = self.client.post(url, {"suggest": "1"})
        self.assertFalse(response.context["form"].errors)
        self.assertEqual(len(response.context["changes"]), 5)
        self.assertFalse(Event.objects.filter(version="7.6").exists())
        data = dict(response.context["form"].data.lists())
        data["confirm"] = response.context["token"]
        self.assertEqual(self.client.post(url, data).status_code, 302)
        nxt = c.children.get(version="7.6")
        self.assertEqual((nxt.day, nxt.offset, nxt.clock), (c.day + timedelta(days=35), 35, time(6)))
        self.assertEqual(nxt.children.count(), 3)
        new_show = nxt.children.get(rule=show.rule)
        self.assertEqual((new_show.offset, new_show.clock), (-13, time(19, 30)))
        for item in [nxt, new_show]:
            self.assertFalse(item.tags.exists() or item.official or item.published or item.locked)
            self.assertFalse(item.characters or item.note)
        self.assertEqual(c.children.get(rule__name="下半卡池").end_day, nxt.day-timedelta(days=1))
        self.assertIsNone(nxt.children.get(rule__name="下半卡池").end_day)
        self.assertContains(self.client.post(url, data), "已续排")
        self.assertEqual(Event.objects.filter(version="7.6").count(), 1)

    def test_extend_first_version_and_override_label(self):
        schedule.releases(self.game, None, [("7.09", BASE)], None)
        first = Event.objects.get()
        url = reverse("extend", args=[first.pk])
        preview = self.client.post(url, {"suggest": "1"})
        defaults = preview.context["form"].data
        self.assertEqual(defaults["version"], "7.10")
        self.assertEqual(defaults["day"], str(BASE+timedelta(days=42)))
        self.save(url, dict(version="8.0", day=BASE+timedelta(days=49), clock=""), 1)
        self.assertEqual(first.children.get().offset, 49)
        self.assertEqual(first.children.get().version, "8.0")

    def test_extend_rejects_unrelated_rules_and_duplicate_version(self):
        a, b, c = self.versions()
        schedule.generate([a, c], [self.game.rule_set.first()])
        url = reverse("extend", args=[c.pk])
        other = a.children.get(rule__isnull=False)
        data = dict(version="7.6", day=c.day+timedelta(days=42), clock="")
        response = self.client.post(url, dict(data, linked=[other.pk]))
        self.assertIn("linked", response.context["form"].errors)
        self.assertContains(self.client.post(url, dict(data, version=a.version)), "已存在")
        self.assertEqual(self.client.post(reverse("extend", args=[other.pk]), data).status_code, 404)
        c.cancelled = True
        c.save()
        self.assertContains(self.client.post(url, data), "已取消")
        self.assertFalse(Event.objects.filter(version="7.6").exists())

    def test_expiry_with_and_without_clock(self):
        tz = ZoneInfo("Asia/Shanghai")
        event = Event(day=BASE, clock=time(12))
        self.assertEqual(expiration_time(event), datetime(2036, 12, 16, 12, tzinfo=tz))
        event.clock = None
        self.assertEqual(expiration_time(event), datetime(2036, 12, 17, tzinfo=tz))

    def test_interval_expiry_uses_end_and_pending_end_stays_open(self):
        tz = ZoneInfo("Asia/Shanghai")
        event = Event(day=BASE, clock=time(11), end_mode=End.NEXT, end_clock=time(15))
        self.assertIsNone(expiration_time(event))
        event.end_day = date(2036, 12, 31)
        self.assertEqual(expiration_time(event), datetime(2036, 12, 31, 15, tzinfo=tz))
        event.end_clock = None
        self.assertEqual(expiration_time(event), datetime(2037, 1, 1, tzinfo=tz))

    def test_board_highlights_elapsed_but_not_live_events(self):
        self.versions()
        self.save(self.new, dict(self.new_data, clock="12:00"))
        self.save(self.new, dict(self.new_data, clock="11:00", end_day=BASE, end_clock="15:00"))
        now = datetime(2036, 12, 16, 12, tzinfo=ZoneInfo("Asia/Shanghai"))
        with patch("planner.views.now", return_value=now):
            page = self.client.get(self.board)
        self.assertContains(page, 'id="show-official"')
        self.assertContains(page, 'class="when expired"', count=1)
        self.assertNotContains(page, 'class="release-day expired"')

    def test_shared_lifecycle_and_game_isolation(self):
        game_event = self.versions()[0]
        shared = self.new + "?game=shared"
        self.save(shared, dict(self.new_data, title="春节", count=2), 2)
        first, second = Event.objects.filter(game=None).order_by("day")
        self.assertEqual(second.source, first)
        self.assertNotContains(self.client.get(self.board), "春节")
        self.assertEqual(self.client.get(reverse("work", args=["versions"]) + "?game=shared").status_code, 404)
        self.edit(first, day=BASE+timedelta(days=1))
        second.refresh_from_db()
        self.assertEqual(second.day, BASE+timedelta(days=8))
        first.refresh_from_db()
        self.assertEqual(self.status([first], published=True).status_code, 409)
        payload = {"revisions": {str(first.pk): first.updated_at.isoformat()}, "changes": {"published": True}}
        self.assertEqual(self.client.post(reverse("shared_status"), payload, content_type="application/json").status_code, 200)
        self.save(reverse("cancel", args=[first.pk]), {}, 1)
        self.assertEqual(self.client.get(self.board+"?game=shared").context["reference"], second)
        game_event.refresh_from_db()
        self.assertFalse(game_event.published)
        self.assertEqual(game_event.day, BASE)

    def test_cross_game_comparison(self):
        a,b,c = self.versions()
        other = Game.objects.last()
        schedule.releases(other, None, [("1.0",BASE), ("1.1", b.day), ("1.2", c.day)], None)
        other.event_set.filter(version="1.2").update(cancelled=True)
        self.save(self.new+"?game=shared", dict(self.new_data, title="春节", day=b.day), 1)
        ref = Event.objects.get(game=None)
        page = self.client.get(self.board + f"?game=shared&ref={ref.pk}")
        self.assertContains(page, "<span>同日</span>", count=2)
        self.assertContains(page, "早 42 天", count=2)
        self.assertContains(page, "晚 42 天", count=1)
        self.assertNotContains(page, "安排版本")
        self.assertNotContains(page, "续排")
        self.assertEqual(len(page.context["timeline"]), 6)
        self.edit(a, duration=35)
        ref.refresh_from_db()
        self.assertEqual(ref.day, b.day)
        self.assertContains(self.client.get(self.board+"?game=shared"), "早 7 天")

    def test_shared_reference_selection_and_nearest_dates(self):
        a, b, c = self.versions()
        for day in (a.day, c.day):
            self.save(self.new+"?game=shared", dict(self.new_data, day=day), 1)
        shared = Event.objects.filter(game=None).last()
        page = self.client.get(self.board+f"?game=shared&ref={shared.pk}")
        self.assertEqual(page.context["timeline"], [b, shared, c])
        self.assertEqual(page.context["reference"], shared)

    def recycle(self, action, e):
        url = reverse(action, args=[e.pk])
        preview = self.client.get(url)
        self.assertEqual(preview.status_code, 200)
        self.assertFalse(preview.context["form"].errors)
        response = self.client.post(url, {"confirm":preview.context["token"]})
        self.assertEqual(response.status_code, 302)
        return preview

    def test_bin_preserves_tag_identity_and_cancelled_status(self):
        self.save(self.new+"?game=shared", self.new_data)
        event = Event.objects.get()
        self.save(reverse("cancel", args=[event.pk]), {})
        self.recycle("trash", event)
        self.assertFalse(Event.objects.exists())
        self.assertEqual(self.client.get(reverse("edit", args=[event.pk])).status_code, 404)
        self.assertContains(self.client.get(reverse("recycle_bin")), event.title)
        self.recycle("restore", event)
        restored = Event.objects.get(pk=event.pk)
        self.assertTrue(restored.cancelled)
        self.assertEqual(restored.tags.count(), 2)
        self.assertContains(self.client.get(reverse("recycle_bin")), "回收站为空")

    def test_delete_middle_version_keeps_later_release_and_relinks_pool(self):
        a,b,c = self.versions()
        schedule.generate([a,b,c], self.game.rule_set.all())
        schedule.recalculate(self.game, {})
        pool = a.children.get(rule__name="下半卡池")
        before = pool.end_day
        preview = self.recycle("trash", b)
        self.assertContains(preview, "将移入回收站 5 条，另调整 2 条关联日程")
        self.assertEqual(sum(change["status"] == "移入回收站" for change in preview.context["changes"]), 5)
        self.assertEqual(Event.objects.count(),10)
        self.assertEqual(schedule.next_release(a),c)
        c.refresh_from_db()
        self.assertEqual(c.day, BASE+timedelta(days=84))
        pool.refresh_from_db()
        self.assertEqual(pool.end_day,c.day-timedelta(days=1))
        self.recycle("restore", b)
        self.assertEqual(Event.objects.count(),15)
        self.assertEqual(schedule.next_release(a),b)
        self.assertEqual(schedule.next_release(b),c)
        pool.refresh_from_db()
        self.assertEqual(pool.end_day,before)

    def test_delete_last_version_releases_slot_and_pending_end(self):
        a,b,c = self.versions()
        schedule.generate([b], [self.game.rule_set.get(name="下半卡池")])
        schedule.recalculate(self.game,{})
        self.recycle("trash",c)
        self.assertIsNone(b.children.get(rule__isnull=False).end_day)
        schedule.releases(self.game,b,[(c.version,c.day)],None)
        self.assertContains(self.client.get(reverse("restore",args=[c.pk])), "已重新使用")
        self.assertEqual(Event.objects.filter(version=c.version).count(),1)

    def test_remove_single_rule_and_regenerate(self):
        a,b,c = self.versions()
        rule = self.game.rule_set.first()
        schedule.generate([a],[rule])
        child = a.children.get(rule=rule)
        self.recycle("trash",child)
        self.assertFalse(a.children.filter(rule=rule).exists())
        self.assertEqual(schedule.generate([a],[rule]),[])
        self.assertContains(self.client.get(reverse("restore",args=[child.pk])), "无法覆盖")

    def test_remove_repeat_keeps_neighbors(self):
        self.save(self.new, dict(self.new_data, count=3))
        a,b,c = Event.objects.order_by("day")
        for target in [b,a]:
            self.recycle("trash",target)
            self.assertEqual(len(self.client.get(self.board).context["groups"]),1)
            self.assertEqual(Event.objects.get(pk=c.pk).day, c.day)
            self.recycle("restore",target)
            self.assertEqual(Event.objects.get(pk=b.pk).source_id, a.pk)
            self.assertEqual(Event.objects.get(pk=c.pk).source_id, b.pk)

    def test_trash_requires_fresh_signed_post_and_staff(self):
        event = self.versions()[0]
        url = reverse("trash",args=[event.pk])
        token = self.client.get(url).context["token"]
        self.client.get(url,{"confirm":token})
        self.client.post(url,{})
        self.assertEqual(Event.objects.count(),3)
        event.note = "修订"
        event.save()
        self.assertContains(self.client.post(url,{"confirm":token}),"重新预览")
        self.client.logout()
        self.assertEqual(self.client.get(url).status_code,302)
        self.assertEqual(self.client.get(reverse("recycle_bin")).status_code,302)
        self.assertEqual(Event.objects.count(),3)
