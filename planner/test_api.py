from datetime import date, datetime, time, timedelta
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone

from . import schedule
from .models import End, Event, Game, Kind, RedeemCode, Removal, Tag
from .views import snapshot

ROOT = "/hoyo_next/"
API = ROOT + "api/v1/"
LIST = API + "events"
CODES = API + "codes"


@override_settings(STATS_FILE=None)
class PublicApiTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.enable = override_settings(API_RATE_FILE=Path(directory.name) / "rate.sqlite3",
                                        API_TRUSTED_PROXIES=set(), API_RATE_LIMIT=60)
        self.enable.enable()
        self.addCleanup(self.enable.disable)
        self.now = timezone.make_aware(datetime(2032, 2, 29, 12))
        local = timezone.localtime
        clock = patch("django.utils.timezone.localtime",
                      side_effect=lambda value=None, *args, **kw: self.now if value is None else local(value, *args, **kw))
        clock.start()
        self.addCleanup(clock.stop)
        self.day = self.now.date()
        self.a, self.b = Game.objects.all()[:2]
        self.other = Kind.objects.get(code="other")
        self.pool = Kind.objects.get(code="pool")

    def event(self, d=0, **values):
        fields = dict(title="单次活动", kind=self.other, day=self.day + timedelta(days=d),
                      published=True, game=self.a, note="后台备注")
        return Event.objects.create(**{**fields, **values})

    def ids(self, path=LIST):
        result = self.client.get(path)
        self.assertEqual(result.status_code, 200, result.content[:200])
        return [e["id"] for e in result.json()["items"]]

    def code(self, value, **values):
        return RedeemCode.objects.create(**{
            "status": "published", "game": self.a, "code": value, "source": "仅供内部核查", **values,
        })

    def test_current_codes_visibility_and_public_fields(self):
        self.code("PRIVATE", status="draft")
        self.code("OFFLINE", status="withdrawn")
        self.code("NOTYET", starts_at=self.now + timedelta(seconds=1))
        self.code("EXPIRED", expires_at=self.now)
        visible = self.code("Test123", starts_at=self.now, reward="星琼 ×100", restrictions="仅限国服",
                            expires_at=self.now.replace(hour=23, minute=59, second=59))
        unknown = self.code("NOEND")
        RedeemCode.objects.filter(pk=visible.pk).update(updated_at=self.now)
        response = self.client.get(CODES)
        self.assertEqual(response.status_code, 200)
        page = response.json()
        self.assertEqual((page["total"], page["limit"], page["offset"], page["timezone"]),
                         (2, 50, 0, "Asia/Shanghai"))
        self.assertNotContains(response, "仅供内部核查")
        self.assertNotContains(response, visible.copy_key.hex)
        entry, second = page["items"]
        self.assertEqual(entry, {
            "id": visible.pk, "game": {"id": self.a.pk, "name": self.a.name}, "code": "Test123",
            "reward": "星琼 ×100", "restrictions": "仅限国服", "starts_at": "2032-02-29T12:00:00+08:00",
            "expires_at": "2032-02-29T23:59:59+08:00", "expiry_date_only": False,
            "updated_at": self.now.isoformat(),
        })
        self.assertEqual(second["id"], unknown.pk)
        for field in ("reward", "restrictions", "starts_at", "expires_at"):
            self.assertIsNone(second[field])

    def test_codes_game_scope_order_and_pagination_match_timeline(self):
        end = self.now + timedelta(hours=12)
        unknown = self.code("NOEND")
        first = self.code("FIRST", expires_at=end, date_only=True)
        second = self.code("SECOND", game=self.b, expires_at=end)
        early = self.code("EARLY", game=self.b, expires_at=end - timedelta(seconds=1))
        RedeemCode.objects.update(created_at=self.now)
        self.assertEqual(self.ids(CODES), [early.pk, second.pk, first.pk, unknown.pk])
        self.assertEqual(self.ids(CODES + f"?game={self.a.pk}"), [first.pk, unknown.pk])
        query = f"?game={self.b.pk}&game={self.a.pk}&game={self.a.pk}"
        html = self.client.get(ROOT + query)
        self.assertEqual(self.ids(CODES + query), [c.pk for c in html.context["codes"]])
        page = self.client.get(CODES + query + "&limit=1&offset=2").json()
        self.assertEqual((page["limit"], page["offset"], page["total"]), (1, 2, 4))
        self.assertEqual(len(page["items"]), 1)
        self.assertTrue(page["items"][0]["expiry_date_only"])
        self.assertEqual(page["items"][0]["expires_at"], "2032-03-01T00:00:00+08:00")
        self.assertEqual(self.ids(CODES + "?game=999999"), [])
        self.assertEqual(self.ids(CODES + "?offset=4"), [])

    def test_codes_reject_event_filters_and_invalid_parameters(self):
        for query in ("?days=7", "?type=pool", "?shared=0", "?published=0", "?source=confirmed",
                      "?limit=101", "?limit=0", "?offset=-1", "?limit=1&limit=2", "?game=0",
                      "?game=abc", "?game=1" + "&game=2" * 32):
            with self.subTest(query=query):
                self.assertEqual(self.client.get(CODES + query).status_code, 422)
        self.assertEqual(self.client.post(CODES).status_code, 405)
        self.assertEqual(self.client.options(CODES)["Access-Control-Allow-Origin"], "*")

    def test_code_cache_revalidates_at_time_boundaries_and_on_withdrawal(self):
        delta = timedelta(seconds=1)
        self.code("SOON", starts_at=self.now + delta, expires_at=self.now + delta * 2)
        other = self.code("ACTIVE")
        initial = self.client.get(CODES)
        cached = self.client.get(CODES, HTTP_IF_NONE_MATCH=initial["ETag"])
        self.assertEqual(cached.status_code, 304)
        self.assertEqual(cached["Access-Control-Allow-Origin"], "*")
        self.now += delta
        started = self.client.get(CODES, HTTP_IF_NONE_MATCH=initial["ETag"])
        self.assertEqual(started.json()["total"], 2)
        self.now += delta
        expired = self.client.get(CODES, HTTP_IF_NONE_MATCH=started["ETag"])
        self.assertEqual(expired.json()["total"], 1)
        other.status = "withdrawn"
        other.save()
        self.assertEqual(self.client.get(CODES, HTTP_IF_NONE_MATCH=expired["ETag"]).json()["items"], [])

    def test_timeline_matches_explicit_calendar_window(self):
        active = self.event(-3, kind=self.pool, end_day=self.day, end_clock=time(12, 1),
                            official=True, characters=["甲", "乙"], link="https://example.org/news")
        self.event(-1, end_day=self.day, end_clock=time(12))
        self.event(clock=time(10))
        holiday = self.event(game=None)
        future = self.event(41, game=self.b)
        self.event(42)
        rows = self.client.get(LIST).json()
        self.assertEqual(rows["timezone"], "Asia/Shanghai")
        self.assertEqual(rows["total"], 3)
        self.assertEqual(rows["end"], "2032-04-10")
        self.assertEqual(self.ids(), [active.pk, holiday.pk, future.pk])
        first, second, _ = rows["items"]
        self.assertTrue(first["ongoing"])
        self.assertEqual(first["end_time"], "12:01")
        self.assertEqual(first["characters"], ["甲", "乙"])
        self.assertEqual(first["source"], "confirmed")
        self.assertEqual(first["link"], active.link)
        self.assertTrue(first["updated_at"].endswith("+08:00"))
        self.assertIsNone(second["game"])
        self.assertIsNone(second["start_time"])
        self.assertEqual(second["source"], "predicted")
        for query in ("", "?days=7", "?official=1", f"?game={self.a.pk}&shared=0", "?type=pool"):
            ctx = self.client.get(ROOT + query).context
            rows = ctx["active"] + [e for day in ctx["days"] for e in day["events"]]
            calendar = LIST + query + ("&" if query else "?") + f"start={self.day}"
            self.assertCountEqual(self.ids(calendar), [e.pk for e in rows])

    def test_public_release_end_follows_only_visible_successor(self):
        update = Kind.objects.get(code="update")
        current = self.event(-10, version="1.0", kind=update, official=True, locked=True)
        path = f"{LIST}/{current.pk}"
        initial = self.client.get(path)
        self.assertTrue(initial.json()["end_pending"])
        self.assertTrue(initial.json()["ongoing"])
        self.assertIsNone(initial.json()["end_date"])
        self.assertIsNone(initial.json()["end_time"])
        other = self.event(1, version="2.0", kind=update, game=self.b)
        following = self.event(2, version="1.1", kind=update, source=current, offset=12,
                               clock=time(11, 30), published=False, title="隐藏排期")
        self.assertEqual(self.client.get(path)["ETag"], initial["ETag"])
        self.assertNotContains(self.client.get(ROOT), "隐藏排期")
        self.assertContains(self.client.get(ROOT), "结束待定")
        self.assertEqual(self.ids(LIST + "?start=2032-04-01&type=update&official=1"), [current.pk])
        following.published = True
        following.save()
        released = self.client.get(path, HTTP_IF_NONE_MATCH=initial["ETag"])
        self.assertEqual(released.status_code, 200)
        self.assertEqual(released.json()["end_date"], "2032-03-02")
        self.assertEqual(released.json()["end_time"], "11:30")
        self.assertFalse(released.json()["end_pending"])
        self.assertEqual(self.ids(LIST + "?start=2032-04-01&type=update&official=1"), [])
        self.assertEqual(self.ids(LIST + "/next"), [other.pk])
        self.assertContains(self.client.get(ROOT + "?official=1"), "11:30 结束")
        following.clock = time(9, 15)
        following.save()
        self.assertEqual(self.client.get(path).json()["end_time"], "09:15")
        following.clock = None
        following.save()
        self.assertIsNone(self.client.get(path).json()["end_time"])
        for field in ["cancelled", "published"]:
            following.cancelled = field == "cancelled"
            following.published = field != "published"
            following.save()
            self.assertEqual(self.client.get(path).json(), initial.json())

    def test_release_handoff_and_explicit_end(self):
        update = Kind.objects.get(code="update")
        a = self.event(-42, version="1", kind=update)
        b = self.event(version="2", kind=update, source=a, clock=time(12))
        self.assertEqual(self.ids(), [b.pk])
        self.assertEqual(self.ids(LIST + "/next"), [])
        self.assertFalse(self.client.get(f"{LIST}/{a.pk}").json()["ongoing"])
        self.assertEqual(self.client.get(ROOT).context["active"], [b])
        self.assertContains(self.client.get(ROOT + "?days=past7"), f'data-event="{a.pk}"', count=1)
        a.end_day = self.day - timedelta(days=20)
        a.end_clock = time(8)
        a.save()
        self.assertNotContains(self.client.get(ROOT + "?days=past7"), f'data-event="{a.pk}"')
        self.assertEqual(self.client.get(f"{LIST}/{a.pk}").json()["end_time"], "08:00")

    def test_visibility_and_dictionaries(self):
        visible = self.event(link="javascript:alert(0)")
        visible.tags.create(name="周年庆")
        hidden = Tag.objects.create(name="内部标签")
        for item in (self.event(published=False), self.event(cancelled=True),
                     self.event(removal=Removal.objects.create(root_id=99))):
            item.tags.add(hidden)
            r = self.client.get(f"{LIST}/{item.pk}")
            self.assertEqual(r.status_code, 404)
            self.assertEqual(r.json(), self.client.get(LIST + "/999999").json())
        self.assertEqual(self.ids(), [visible.pk])
        detail = self.client.get(f"{LIST}/{visible.pk}").json()
        self.assertIsNone(detail["link"])
        self.assertFalse({"note", "published", "locked", "rule", "offset"} & detail.keys())
        self.assertEqual(self.client.get(API + "tags").json(), detail["tags"])
        self.assertNotContains(self.client.get(ROOT + "docs/"), hidden.name)
        self.assertIn(detail["game"], self.client.get(API + "games").json())
        self.assertIn(detail["type"], self.client.get(API + "types").json())

    def test_filters_and_pagination(self):
        tag = Tag.objects.create(name="限定")
        a = self.event(2, official=True)
        b = self.event(1, game=self.b, official=True)
        c = self.event(game=None, official=True)
        self.event(1)
        self.event(1, official=True, kind=self.pool)
        for e in (a, b, c):
            e.tags.add(tag)
        query = LIST + f"?game={self.a.pk}&game={self.b.pk}&tag={tag.pk}&type=other&source=confirmed"
        self.assertEqual(self.ids(query), [c.pk, b.pk, a.pk])
        self.assertEqual(self.ids(query + "&shared=0"), [b.pk, a.pk])
        page = self.client.get(query + "&limit=1&offset=1").json()
        self.assertEqual(page["total"], 3)
        self.assertEqual([e["id"] for e in page["items"]], [b.pk])
        self.assertEqual(len(self.ids(LIST + "?source=predicted")), 1)

    def test_overlap_and_history(self):
        past = self.event(-4, kind=self.pool, end_day=self.day - timedelta(days=2))
        self.event(-3)
        midnight = self.event(-2, clock=time(0))
        self.event(-1)
        expired = self.event(clock=time(8))
        self.assertEqual(self.ids(), [])
        self.assertEqual(self.ids(LIST + "?start=2032-02-27&end=2032-02-27"), [past.pk, midnight.pk])
        self.assertEqual(self.ids(LIST + "?start=2032-02-29&days=1"), [expired.pk])
        self.assertEqual(self.client.get(f"{LIST}/{midnight.pk}").json()["start_time"], "00:00")

    def test_upcoming_order_and_pending_end(self):
        pending = self.event(-2, kind=self.pool, end_mode=End.NEXT, end_clock=time(18))
        today = self.event()
        timed = self.event(clock=time(13))
        self.event(43)
        first = self.client.get(LIST).json()["items"][0]
        self.assertTrue(first["end_pending"] and first["ongoing"])
        self.assertIsNone(first["end_time"])
        self.assertEqual(first["id"], pending.pk)
        self.assertEqual(self.ids(LIST + "/next"), [timed.pk])
        self.assertEqual(self.ids(LIST + "/next?days=1&limit=5"), [timed.pk, today.pk])
        self.assertEqual(self.ids(LIST + "/next?type=pool"), [])

    def test_invalid_queries(self):
        for path in ("?days=0", "?days=367", "?limit=101", "?offset=-1", "?game=abc",
                     "?game=9223372036854775808", "?tag=-1", "?source=other", "?type=x&type=y",
                     "?start=2031-02-29", "?start=9999-12-31", "?start=2031-02-01&end=2030-01-01",
                     "?start=2032-01-01&end=2033-01-01", "?days=2&end=2032-03-02", "?start=1234",
                     "?source=predicted&official=1", "?published=0", "/0", "/next?offset=20"):
            with self.subTest(path=path):
                r = self.client.get(LIST + path)
                self.assertEqual(r.status_code, 422, r.content[:150])
                self.assertIn("detail", r.json())

    def test_etag_follows_short_version_and_withdrawal(self):
        last = schedule.releases(self.a, None, [("7.3", date(2032, 3, 1)), ("7.4", date(2032, 4, 12)),
                                                ("7.5", date(2032, 5, 24))], None)
        child = self.event(source=last, offset=-10, day=last.day - timedelta(days=10))
        path = f"{LIST}/{child.pk}"
        initial = self.client.get(path)
        headers = {"HTTP_IF_NONE_MATCH": initial["ETag"]}
        cached = self.client.get(path, **headers)
        self.assertEqual(cached.status_code, 304)
        self.assertEqual(cached["Access-Control-Allow-Origin"], "*")
        self.assertEqual(cached["ETag"], initial["ETag"])
        original = snapshot(self.a)
        anchor = last.source
        anchor.offset = 35
        anchor.day -= timedelta(days=7)
        anchor.save()
        schedule.recalculate(self.a, original)
        new = self.client.get(path, **headers)
        self.assertEqual(new.status_code, 200)
        self.assertNotEqual(initial["ETag"], new["ETag"])
        self.assertEqual(new.json()["start_date"], "2032-05-07")
        self.assertEqual(new.json()["id"], child.pk)
        Event.objects.filter(pk=child.pk).update(published=False)
        self.assertEqual(self.client.get(path, HTTP_IF_NONE_MATCH=new["ETag"]).status_code, 404)

    def test_etag_changes_when_time_passes(self):
        self.event(-1, end_day=self.day, end_clock=time(12, 1))
        initial = self.client.get(LIST)
        self.now += timedelta(minutes=1)
        new = self.client.get(LIST, HTTP_IF_NONE_MATCH=initial["ETag"])
        self.assertEqual(new.status_code, 200)
        self.assertEqual(new.json()["total"], 0)

    def test_cors_read_only(self):
        self.assertEqual(self.client.options(LIST)["Access-Control-Allow-Methods"], "GET, OPTIONS")
        self.assertNotIn("Access-Control-Allow-Origin", self.client.get(ROOT))
        for method in ("post", "patch", "put", "delete"):
            r = getattr(self.client, method)(LIST)
            self.assertEqual(r.status_code, 405)
            self.assertNotIn("Access-Control-Allow-Credentials", r)
            self.assertEqual(r["Access-Control-Allow-Origin"], "*")
        self.assertEqual(self.client.get(API + "missing").status_code, 404)

    @override_settings(API_RATE_LIMIT=2)
    def test_limit_across_routes_and_proxies(self):
        with patch("planner.api_http.time.time", return_value=125) as now:
            self.assertEqual(self.client.get(LIST)["X-RateLimit-Remaining"], "1")
            self.assertEqual(self.client.get(API + "tags")["X-RateLimit-Remaining"], "0")
            blocked = self.client.get(LIST, HTTP_X_REAL_IP="192.0.2.1")
            self.assertEqual(blocked.status_code, 429)
            self.assertEqual(blocked["Retry-After"], "55")
            self.assertEqual(self.client.get(ROOT).status_code, 200)
            with self.settings(API_TRUSTED_PROXIES={"127.0.0.1"}):
                self.assertEqual(self.client.get(LIST, HTTP_X_REAL_IP="192.0.2.1").status_code, 200)
                self.assertEqual(self.client.get(LIST, HTTP_X_REAL_IP="invalid").status_code, 429)
            now.return_value = 180
            self.assertEqual(self.client.get(LIST).status_code, 200)

    def test_limiter_unavailable(self):
        with patch("planner.api_http.consume", side_effect=sqlite3.OperationalError):
            self.assertEqual(self.client.get(LIST).status_code, 503)
            self.assertEqual(self.client.get(ROOT).status_code, 200)

    def test_schema_and_local_docs(self):
        schema = self.client.get(ROOT + "openapi.json").json()
        self.assertEqual(set(schema["paths"]), {API + path for path in
                         ("events", "events/next", "events/{id}", "codes", "games", "types", "tags")})
        for op in schema["paths"].values():
            self.assertEqual(list(op), ["get"])
        params = schema["paths"][CODES]["get"]["parameters"]
        self.assertEqual({p["name"] for p in params}, {"game", "limit", "offset"})
        docs = self.client.get(ROOT + "docs/")
        self.assertContains(docs, LIST)
        self.assertContains(docs, 'data-path="codes"')
        self.assertContains(docs, CODES)
        self.assertContains(docs, "expiry_date_only")
        self.assertContains(self.client.get(ROOT + "docs/swagger/"), ROOT + "openapi.json")
