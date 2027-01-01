from datetime import datetime, time, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.test import TestCase, override_settings
from django.urls import reverse

from .models import End, Event, Game, Kind, RedeemCode, Tag
from .schedule import move_to_bin


@override_settings(STATS_FILE=None)
class TimelineTests(TestCase):
    now = datetime(2030, 12, 31, 12, 15, tzinfo=ZoneInfo("Asia/Shanghai"))

    @classmethod
    def setUpTestData(cls):
        cls.games = list(Game.objects.all())
        cls.kinds = {k.code: k for k in Kind.objects.all()}

    def setUp(self):
        self.url = reverse("timeline")
        p = patch("planner.timeline.timezone.localtime", return_value=self.now)
        self.localtime = p.start()
        self.addCleanup(p.stop)

    def event(self, title, day=0, game=0, kind="other", **kw):
        return Event.objects.create(
            game=self.games[game] if game is not None else None, kind=self.kinds[kind],
            day=self.now.date() + timedelta(days=day), title=title,
            published=kw.pop("published", True), **kw)

    def page(self, **params):
        return self.client.get(self.url, params)

    def test_public_routes_and_methods(self):
        self.assertRedirects(self.client.get("/hoyo_next?days=7"), self.url+"?days=7", 301)
        self.assertRedirects(self.client.get("/"), self.url)
        self.assertEqual(self.client.post(self.url).status_code, 403)
        self.assertEqual(self.client.put(self.url).status_code, 405)
        self.assertEqual(self.client.get(reverse("board")).status_code, 302)
        self.assertIn("no-store", self.page()["Cache-Control"])

    @override_settings(SITE={"icp": "legacy-site-id", "home": "/home/"})
    def test_site_footer_belongs_to_host(self):
        page = self.page()
        self.assertContains(page, "非官方日程 · 预测日期及历年惯例活动仅供参考", count=1)
        self.assertContains(page, 'href="/home/"')
        for value in ("legacy-site-id", "beian.miit.gov.cn", "site-contact.js", "<footer"):
            self.assertNotContains(page, value)

    def test_no_private_event_or_metadata(self):
        for i, opt in enumerate([{"published":False}, {"cancelled":True}, {}]):
            e = self.event("未公开日程"+str(i), **opt)
            e.tags.add(Tag.objects.create(name="私有标签"+str(i)))
            if i == 2:
                move_to_bin(e)
        self.event("开放活动", note="内部备注", link="javascript:private()")
        page = self.page()
        self.assertContains(page, "开放活动")
        for value in ["未公开日程", "私有标签", "内部备注", "javascript:private", "/admin/"]:
            self.assertNotContains(page, value)

    def test_time_and_grouping(self):
        self.event("跨年活动", 1)
        self.event("当天待定")
        self.event("当天已过", clock=time(12,14))
        self.event("当天即将", clock=time(12,20))
        self.event("边界包含", 41)
        self.event("边界排除", 42)
        page = self.page()
        self.assertEqual([d["relative"] for d in page.context["days"]], ["今天","明天","41 天后"])
        self.assertEqual([e.title for e in page.context["days"][0]["events"]],
                         ["当天已过", "当天即将", "当天待定"])
        self.assertContains(page,"2031年1月1日")
        self.assertNotContains(page,"边界排除")
        self.assertContains(self.page(days="all"),"边界排除")
        self.assertNotContains(self.page(days="7"),"边界包含")
        self.assertEqual(self.page(days="n/a").context["count"], 5)

    def test_presets_include_all_of_today_and_its_tags(self):
        early = self.event("原神立绘", kind="art", clock=time(0))
        noon = self.event("中午立绘", kind="art", clock=time(12))
        late = self.event("晚间立绘", kind="art", clock=time(23, 59))
        untimed = self.event("未定时刻", kind="art")
        early.tags.create(name="早间")
        late.tags.create(name="夜间")
        untimed.tags.create(name="仅日期")
        yesterday = self.event("昨日立绘", -1, kind="art", clock=time(23, 59))
        tomorrow = self.event("明日立绘", 1, kind="art", clock=time(0))
        for span in ("7", "14", "42", "84", "all", "past7", "past14", "past42", "past84", "past"):
            with self.subTest(span=span):
                page = self.page(days=span, game=self.games[0].pk, type="art")
                days = page.context["days"]
                self.assertEqual(days[0]["date"], self.now.date())
                self.assertCountEqual(days[0]["events"], [early, noon, late, untimed])
                self.assertEqual(days[1]["events"], [yesterday if span.startswith("past") else tomorrow])
                self.assertEqual(page.context["count"], 5)
                self.assertEqual([t.name for t in page.context["tags"]], ["早间", "夜间", "仅日期"])
        self.assertEqual(self.page(days="7", tag=early.tags.get().pk).context["count"], 1)
        self.assertEqual(self.page(days="past7", tag=late.tags.get().pk).context["count"], 1)

    def test_refresh_moves_pool_back_to_today_until_midnight(self):
        self.event("卡池开关", kind="pool", clock=time(12, 16),
                   end_day=self.now.date(), end_clock=time(12, 20))
        self.event("其他游戏", game=1, clock=time(12, 15, 30))
        params = {"game": self.games[0].pk}
        page = self.page(**params)
        self.assertContains(page, 'data-refresh-after="61"')
        self.assertEqual(page.context["count"], 1)
        self.localtime.return_value = self.now.replace(minute=16, second=1)
        page = self.page(**params)
        self.assertEqual(page.context["refresh_after"], 240)
        self.assertEqual(len(page.context["active"]), 1)
        self.assertEqual(page.context["count"], 0)
        self.localtime.return_value = self.now.replace(minute=20)
        page = self.page(**params)
        self.assertEqual(page.context["active"], [])
        self.assertContains(page, "卡池开关", count=1)
        self.localtime.return_value = (self.now + timedelta(days=1)).replace(hour=0, minute=0)
        self.assertNotContains(self.page(**params), "卡池开关")
        self.assertContains(self.page(days="past7", **params), "卡池开关", count=1)

    def test_refresh_at_beijing_midnight_and_date_only_end(self):
        self.event("当天截止", -1, end_day=self.now.date())
        self.event("元旦", 1, game=None)
        self.localtime.return_value = self.now.replace(hour=23, minute=59, second=59, microsecond=500000)
        page = self.page()
        self.assertEqual(page.context["refresh_after"], 1)
        self.assertContains(page, "当天截止")
        self.assertContains(page, "明天")
        self.localtime.return_value += timedelta(seconds=1)
        page = self.page()
        self.assertNotContains(page, "当天截止")
        self.assertContains(page, "今天")
        self.assertEqual(page.context["refresh_after"], 86400)

    def test_interval_boundaries_and_pending(self):
        self.event("今天结束", -2, kind="pool", end_day=self.now.date(), end_clock=time(12,15))
        self.event("昨天结束", -2, kind="pool", end_day=self.now.date()-timedelta(days=1))
        self.event("上午立绘", kind="art", clock=time(10))
        self.event("临近关闭", -2, kind="pool", end_day=self.now.date(), end_clock=time(12,16))
        self.event("持续到今天", -3, end_day=self.now.date())
        self.event("截止不确定", -2, kind="pool", end_mode=End.NEXT)
        self.event("刚开始", clock=time(12,15), end_day=self.now.date())
        self.event("稍后开放", clock=time(12,16), end_day=self.now.date())
        page = self.page()
        self.assertNotContains(page, "昨天结束")
        self.assertContains(page, "12:15 结束", count=1)
        self.assertEqual([d["date"] for d in page.context["days"]], [self.now.date()])
        self.assertEqual([e.title for e in page.context["days"][0]["events"]],
                         ["上午立绘", "今天结束", "稍后开放"])
        self.assertContains(page, "临近关闭", count=1)
        self.assertNotContains(page,"待定")
        self.assertEqual([e.title for e in page.context["active"]],
                         ["临近关闭","持续到今天","刚开始","截止不确定"])
        self.assertEqual(page.context["count"], 3)

    def test_shared_multi_game_and_other_filters(self):
        tag = Tag.objects.create(name="周年庆")
        e = self.event("月光活动", game=1, kind="preview", official=True)
        e.tags.add(tag)
        self.event("另一次活动", game=0, kind="preview", official=True)
        self.event("未确认活动", game=1, kind="preview").tags.add(tag)
        self.event("其他游戏活动", game=2)
        self.event("通用节日", game=None, official=True)
        pair = [g.pk for g in self.games[:2]]
        page = self.page(game=pair)
        self.assertEqual(page.context["count"],4)
        self.assertContains(page,"通用节日",count=1)
        self.assertNotContains(page,"其他游戏活动")
        self.assertNotContains(self.page(game=pair,shared="0"),"通用节日")
        page = self.page(game=pair, type="preview", official="1", tag=tag.pk)
        self.assertContains(page,"月光活动")
        self.assertEqual(page.context["count"],1)

    def test_multi_type_with_game_and_time_filters(self):
        active = self.event("进行中卡池", -1, kind="pool", official=True, end_day=self.now.date())
        self.event("公开前瞻", kind="preview", official=True)
        self.event("未选版更", kind="update", official=True)
        self.event("另一款游戏", kind="preview", game=1, official=True)
        self.event("未确认前瞻", kind="preview")
        page = self.page(game=self.games[0].pk, type=["preview", "pool", "preview", "unknown"], official="1")
        self.assertEqual(page.context["selected_types"], ["preview", "pool"])
        self.assertEqual(page.context["active"], [active])
        self.assertEqual(page.context["count"], 1)
        self.assertContains(page, "公开前瞻")
        self.assertContains(page, 'name="type" value="pool" checked')
        self.assertContains(page, 'name="type" value="preview" checked')
        self.assertContains(page, 'id="all-types" aria-pressed="false"')
        self.assertContains(page, 'form="reset-filters"')
        self.assertNotContains(page, '<select name="type"')

    def test_type_links_and_unknown_types(self):
        self.event("未来版更", 60, kind="update")
        self.event("近期立绘", kind="art")
        self.assertContains(self.page(type="art"), "近期立绘")
        self.assertContains(self.page(type="unknown"), 'id="all-types" aria-pressed="true"')
        page = self.page(type=["update","pool"])
        self.assertEqual(page.context["count"], 0)
        self.assertContains(page, "重置筛选")
        future = self.client.get(self.url + "?" + page.context["future_query"])
        self.assertEqual(future.context["selected_types"], ["update","pool"])
        self.assertContains(future, "未来版更")
        self.assertNotContains(future, "近期立绘")

    def test_tag_options_follow_games_and_shared_events(self):
        common, first, second, holiday, expired = [
            Tag.objects.create(name=name) for name in ("共用", "独有甲", "独有乙", "节假日", "过去")
        ]
        a, b = self.games[:2]
        self.event("游戏甲").tags.add(common, first)
        self.event("游戏乙", game=1, day=55).tags.add(common, second)
        self.event("节日", game=None).tags.add(holiday)
        self.event("已结束", day=-1).tags.add(expired)
        page = self.page(game=a.pk, tag=second.pk)
        self.assertEqual(page.context["tags"], [common, first, holiday])
        self.assertIsNone(page.context["tag"])
        self.assertNotContains(page, "独有乙")
        self.assertEqual(page.context["count"], 2)
        self.assertNotIn("tag=", page.context["future_query"])
        page = self.page(game=[a.pk, b.pk], shared="0", tag=first.pk)
        self.assertEqual(page.context["tags"], [common, first, second])
        self.assertEqual(page.context["tag"], first)
        self.assertEqual(page.context["count"], 1)
        page = self.page(game=b.pk, shared="0", tag=first.pk, days="all")
        self.assertEqual(page.context["tags"], [common, second])
        self.assertContains(page, "游戏乙")

    def test_type_icons_and_confirmation_text(self):
        for kind in self.kinds:
            self.event(kind, kind=kind, official=True)
        page = self.page(official="1")
        self.assertContains(page, "仅看已确认")
        self.assertContains(page, "已确认")
        self.assertNotContains(page, "官宣")
        self.assertNotContains(page, 'class="when"')
        for kind in self.kinds:
            self.assertContains(page, f'kind-{kind}"')

    @override_settings(SITE={})
    def test_detail_changes_and_withdrawal(self):
        event = self.event("本期卡池", kind="pool", characters=["角色·甲", "角色乙"],
                           link="https://example.com/notice")
        page = self.page()
        self.assertNotContains(page,"时间待定")
        for value in ('<span role="listitem">角色·甲</span><span role="listitem">角色乙</span>',
                      "https://example.com/notice", "个人预测", "纠错此日程"):
            self.assertContains(page,value)
        self.assertNotContains(page,"<img")
        event.day += timedelta(days=3)
        event.save()
        self.assertContains(self.page(), "3 天后")
        event.published = False
        event.save()
        self.assertNotContains(self.page(), "本期卡池")

    def test_queries_do_not_scale_per_event_or_code(self):
        self.event("第一条")
        # Five schedule queries, next code activation and the current code list.
        with self.assertNumQueries(7):
            self.page()
        for i in range(12):
            self.event(f"额外事件{i}", game=i%5)
            RedeemCode.objects.create(game=self.games[i%5], code=f"TEST{i}", status="published")
        with self.assertNumQueries(7):
            self.page()

    def test_history_windows_and_tags(self):
        tag = Tag.objects.create(name="往期标签")
        self.event("窗口外", -7)
        self.event("首日", -6, kind="art").tags.add(tag)
        self.event("跨入窗口", -13, kind="pool", end_day=self.now.date()-timedelta(days=5))
        self.event("昨日", -1, game=None)
        self.event("已经结束", clock=time(11))
        self.event("即将开始", clock=time(12, 20))
        self.event("未定时刻")
        self.event("私有记录", -2, published=False)
        page = self.page(days="past7")
        self.assertEqual([d["relative"] for d in page.context["days"]], ["今天","昨天","6 天前","13 天前"])
        self.assertEqual(page.context["refresh_after"], 301)
        for name in ["窗口外", "私有记录"]:
            self.assertNotContains(page, name)
        for name in ["已经结束", "即将开始", "未定时刻"]:
            self.assertContains(page, name, count=1)
        self.assertContains(page, "往期标签")
        self.assertEqual(self.page(days="past7", type=["pool","art"], tag=tag.pk).context["count"], 1)
        self.assertEqual(self.page(days="past", shared="0").context["count"], 6)
        self.assertNotContains(self.page(), "往期标签")

    def test_custom_dates_and_history_across_year(self):
        self.event("元旦活动", 1)
        self.event("跨年日程", -3, end_day=self.now.date()+timedelta(days=1))
        self.event("早已结束", -376)
        page = self.page(days="custom", start="2031-01-01", end="2031-01-01")
        self.assertContains(page, "元旦活动", count=1)
        self.assertContains(page, "跨年日程", count=1)
        self.assertNotContains(page, "早已结束")
        self.assertContains(self.page(days="past"), "2029年")
        self.assertContains(self.page(days="custom", start="2031-01-02", end="2031-01-01"), "不能早于")
        self.assertContains(self.page(days="custom", start="bogus"), "有效的开始")

    def test_update_log_is_inline(self):
        page = self.page()
        self.assertContains(page, '<dialog id="changelog"', count=1)
        self.assertContains(page, 'aria-controls="changelog"')
        self.assertContains(page, '<strong>v1.3.1</strong> <span>最新</span>', count=1)
        self.assertContains(page, 'v1.3.0', count=1)
        self.assertContains(page, 'aria-controls="feedback"')
        self.assertNotContains(page, '排期工作台')
        self.assertNotContains(page, "v1.2.0")
        self.assertNotContains(page, "按最新模板批量修正")
        self.assertContains(page, "v1.1.1", count=1)
        self.assertContains(page, "v1.1.0", count=1)
        self.assertNotContains(page, "/changelog/")
