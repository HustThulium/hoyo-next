from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta
from io import StringIO
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command, CommandError
from django.http import HttpResponse
from django.test import Client, RequestFactory, TestCase
from django.utils import timezone

from .metrics import RequestCounts, record, report
from .snapshots import PLANNER, STATS, backup_status, manifest, set_stats_backup, snapshot, stats_backup_enabled

ROOT = "/hoyo_next/"
STATS_URL = ROOT + "admin/stats/"
API = ROOT + "api/v1/"


class IsolatedOps(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.stats = self.data / STATS
        self.enterContext(self.settings(DATA=self.data, STATS_FILE=self.stats, API_RATE_LIMIT=60,
                                        API_RATE_FILE=self.data / "limit.sqlite3", BACKUP_HOUR=4))
        self.today = timezone.localdate()


class RequestTests(IsolatedOps):
    def test_private_admin(self):
        with self.settings(PRIVATE_ADMIN=True, ALLOWED_HOSTS=["example.org", "127.0.0.1"]):
            for path in ("admin/", "admin/login/", "admin/stats/", "admin/setup/", "admin/codes/",
                         "admin/feedback/", "admin/feedback/1/"):
                self.assertEqual(self.client.get(ROOT + path, HTTP_HOST="example.org").status_code, 404)
            self.assertEqual(self.client.get(ROOT, HTTP_HOST="example.org").status_code, 200)
            self.assertEqual(self.client.get(STATS_URL, HTTP_HOST="127.0.0.1:18742").status_code, 302)

    def test_page_and_api_independent(self):
        self.client.get(ROOT)
        self.client.get(ROOT + "?game=1&shared=0")
        self.assertEqual(report(self.today, 7)["api"], 0)
        events = self.client.get(API + "events")
        self.client.get(API + "events", HTTP_IF_NONE_MATCH=events["ETag"])
        self.client.get(API + "events/next")
        self.client.get(API + "events/99")
        self.client.get(API + "events/101")
        self.client.get(API + "events?limit=101")
        self.client.post(API + "types")
        self.client.get(API + "unknown-route")
        for path in ("docs/", "docs/swagger/", "openapi.json", "admin/", "health/", "static/unknown"):
            self.client.get(ROOT + path)
        self.client.options(API + "games")
        self.client.head(ROOT)
        data = report(self.today, 7)
        self.assertEqual((data["pages"], data["api"], data["errors"]), (2, 8, 5))
        self.assertEqual(dict(data["codes"]), {200: 4, 304: 1, 404: 3, 405: 1, 422: 1})
        rows = {row["name"]: row for row in data["endpoints"]}
        self.assertEqual(rows["events/{id}"]["total"], 2)
        self.assertEqual(rows["events"]["cached"], 1)
        self.assertEqual(rows["other"]["errors"], 1)

    def test_rejected_and_unavailable(self):
        with self.settings(API_RATE_LIMIT=1), patch("planner.api_http.time.time", return_value=125):
            self.client.get(API + "tags")
            self.client.get(API + "games")
        with patch("planner.api_http.consume", side_effect=sqlite3.OperationalError):
            self.client.get(API + "types")
        data = report(self.today, 7)
        self.assertEqual((data["limited"], data["errors"], data["api"]), (1, 2, 3))
        self.assertEqual(dict(data["codes"]), {200: 1, 429: 1, 503: 1})

    def test_code_queries_have_separate_counters(self):
        path = API + "codes"
        initial = self.client.get(path)
        self.client.get(path, HTTP_IF_NONE_MATCH=initial["ETag"])
        self.client.get(path + "?shared=0")
        rows = report(self.today, 7)["endpoints"]
        codes = next(row for row in rows if row["name"] == "codes")
        self.assertEqual((codes["total"], codes["cached"], codes["errors"]), (3, 1, 1))

    def test_dashboard_is_private_and_not_counted(self):
        user = get_user_model().objects.create_superuser("tester")
        self.assertEqual(self.client.get(STATS_URL).status_code, 302)
        self.client.force_login(get_user_model().objects.create_user("viewer"))
        self.assertEqual(self.client.get(STATS_URL).status_code, 302)
        self.client.force_login(user)
        r = self.client.get(STATS_URL + "?days=9999")
        self.assertContains(r, "所选时段暂无请求")
        self.assertEqual(r.context["span"], 7)
        self.assertIn("no-store", r["Cache-Control"])
        self.assertFalse(self.stats.exists())
        record(self.today - timedelta(days=8), "timeline", 200, 12)
        record(self.today, "events", 429)
        self.assertEqual(self.client.get(STATS_URL).context["pages"], 0)
        r = self.client.get(STATS_URL + "?days=30")
        self.assertEqual((r.context["pages"], r.context["api"]), (12, 1))
        self.assertEqual(len(r.context["trend"]), 30)
        self.assertEqual(len(self.client.get(STATS_URL + "?days=90").context["trend"]), 90)

    def test_date_boundary_and_zero_filling(self):
        handler = RequestCounts(lambda request: HttpResponse(status=500))
        req = RequestFactory().get(ROOT)
        with patch("planner.metrics.timezone.localdate", return_value=self.today - timedelta(days=6)):
            handler(req)
        record(self.today - timedelta(days=7), "events", 200, 9)
        data = report(self.today, 7)
        self.assertEqual(data["trend"][0]["errors"], 1)
        self.assertEqual(data["trend"][-1]["page"], 0)
        self.assertEqual(data["total"], 1)

    def test_normalized_logging_and_storage(self):
        with self.assertLogs("hoyo.requests", level="INFO") as logs:
            self.client.get(API + "events/123456?private=SECRET", REMOTE_ADDR="192.0.2.8")
        result = " ".join(logs.output)
        self.assertIn("route=events/{id}", result)
        for part in ("123456", "SECRET", "192.0.2.8"):
            self.assertNotIn(part, result)
        with closing(sqlite3.connect(self.stats)) as db:
            self.assertEqual(db.execute("SELECT route FROM hits").fetchall(), [("events/{id}",)])

    def test_statistics_failure_is_non_fatal(self):
        self.stats.write_bytes(b"invalid data")
        with self.assertLogs("hoyo.requests", level="WARNING"):
            self.assertEqual(self.client.get(ROOT).status_code, 200)
            self.assertEqual(self.client.get(API + "events").status_code, 200)
            self.client.force_login(get_user_model().objects.create_superuser("tester"))
            self.assertContains(self.client.get(STATS_URL), "统计数据暂时无法读取")

    def test_concurrent_counters(self):
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(lambda _: record(self.today, "events", 200), range(32)))
        self.assertEqual(report(self.today, 7)["api"], 32)


class BackupTests(IsolatedOps):
    def setUp(self):
        super().setUp()
        self.now = timezone.make_aware(datetime(2030, 1, 1, 4))
        self.planner = self.data / PLANNER
        with closing(sqlite3.connect(self.planner)) as db, db:
            db.execute("CREATE TABLE django_migrations (app TEXT, name TEXT)")
            for name in ("auth_user", "planner_event", "planner_changebatch"):
                db.execute(f"CREATE TABLE {name} (id INTEGER PRIMARY KEY)")
            db.execute("INSERT INTO planner_event VALUES (42)")

    def test_redeem_codes_required_only_after_migration(self):
        with closing(sqlite3.connect(self.planner)) as db, db:
            db.execute("INSERT INTO django_migrations VALUES ('planner', '0006_redeem_code')")
        with self.assertRaisesMessage(CommandError, "缺少兑换码表"):
            snapshot(self.now)
        with closing(sqlite3.connect(self.planner)) as db, db:
            db.execute("CREATE TABLE planner_redeemcode (code TEXT)")
            db.execute("INSERT INTO planner_redeemcode VALUES ('DEMO')")
        backup = snapshot(self.now)
        restored = self.data / "restored"
        call_command("restore_copy", backup, restored, stdout=StringIO())
        with closing(sqlite3.connect(restored / PLANNER)) as db:
            self.assertEqual(db.execute("SELECT code FROM planner_redeemcode").fetchall(), [("DEMO",)])

    def test_daily_once_and_catchup(self):
        with patch("django.utils.timezone.localtime", return_value=self.now - timedelta(minutes=1)):
            call_command("autobackup", once=True)
            self.assertFalse((self.data / "backups").exists())
        with patch("django.utils.timezone.localtime", return_value=self.now + timedelta(hours=5)):
            call_command("autobackup", once=True)
            call_command("autobackup", once=True)
        self.assertEqual(len(list((self.data / "backups").iterdir())), 1)
        self.assertEqual(backup_status(self.now)["state"], "ready")
        self.assertEqual(backup_status(self.now - timedelta(minutes=1))["state"], "ready")
        self.assertEqual(backup_status(self.now + timedelta(days=1))["state"], "late")
        self.assertFalse(backup_status(self.now)["stats"])

    def test_feedback_required_after_upgrade_and_restored_privately(self):
        with closing(sqlite3.connect(self.planner)) as db, db:
            db.execute("INSERT INTO django_migrations VALUES ('planner', '0007_feedback')")
        with self.assertRaisesMessage(CommandError, "缺少反馈表"):
            snapshot(self.now)
        with closing(sqlite3.connect(self.planner)) as db, db:
            db.execute("CREATE TABLE planner_feedback (message TEXT)")
            db.execute("INSERT INTO planner_feedback VALUES ('留言')")
        restored = self.data / "restored"
        call_command("restore_copy", snapshot(self.now), restored, stdout=StringIO())
        with closing(sqlite3.connect(restored / PLANNER)) as db:
            self.assertEqual(db.execute("SELECT message FROM planner_feedback").fetchall(), [("留言",)])

    def test_stats_backup_switch(self):
        record(self.today, "events", 200, 3)
        self.client.force_login(get_user_model().objects.create_superuser("tester"))
        self.assertContains(self.client.get(STATS_URL), 'aria-checked="false"')
        first = snapshot(self.now, automatic=True)
        self.assertEqual(set(manifest(first)["files"]), {PLANNER})
        self.assertFalse((first / STATS).exists())
        self.assertEqual(set(manifest(snapshot(self.now))["files"]), {PLANNER})
        result = self.client.post(STATS_URL + "?days=30", {"backup_stats": "1"})
        self.assertEqual(result.url, STATS_URL + "?days=30#backup")
        self.assertContains(self.client.get(STATS_URL), 'aria-checked="true"')
        self.assertIsNone(snapshot(self.now, automatic=True))
        second = snapshot(self.now + timedelta(days=1), automatic=True)
        self.assertIn(STATS, manifest(second)["files"])
        self.client.post(STATS_URL, {"backup_stats": "0"})
        self.assertFalse(stats_backup_enabled())
        record(self.today, "events", 200)
        self.assertEqual(report(self.today, 7)["api"], 4)
        self.assertNotIn(STATS, manifest(snapshot(self.now + timedelta(days=2)))["files"])
        self.assertIn(STATS, manifest(second)["files"])

    def test_setting_requires_staff_and_csrf(self):
        data = {"backup_stats": "1"}
        self.assertEqual(self.client.post(STATS_URL, data).status_code, 302)
        self.client.force_login(get_user_model().objects.create_user("viewer"))
        self.assertEqual(self.client.post(STATS_URL, data).status_code, 302)
        admin = get_user_model().objects.create_superuser("tester")
        guarded = Client(enforce_csrf_checks=True)
        guarded.force_login(admin)
        self.assertEqual(guarded.post(STATS_URL, data).status_code, 403)
        self.client.force_login(admin)
        self.assertEqual(self.client.post(STATS_URL, {"backup_stats": "invalid"}).status_code, 400)
        self.assertFalse(stats_backup_enabled())

    def test_restore_snapshot_and_refuse_overwrite(self):
        set_stats_backup(True)
        record(self.today, "events", 200, 3)
        out = StringIO()
        call_command("backup", stdout=out)
        target = Path(out.getvalue().strip())
        self.assertEqual(set(manifest(target)["files"]), {PLANNER, STATS})
        record(self.today, "events", 200, 2)
        restore = self.data / "restored"
        call_command("restore_copy", str(target), str(restore), stdout=StringIO())
        with closing(sqlite3.connect(restore / PLANNER)) as db:
            self.assertEqual(db.execute("SELECT id FROM planner_event").fetchone(), (42,))
        with self.settings(STATS_FILE=restore / STATS):
            self.assertEqual(report(self.today, 7)["api"], 3)
        with self.assertRaises(CommandError):
            call_command("restore_copy", str(target), str(self.data))
        self.assertEqual(report(self.today, 7)["api"], 5)

    def test_legacy_copy(self):
        restore = self.data / "restored"
        call_command("restore_copy", str(self.planner), str(restore), stdout=StringIO())
        self.assertEqual(set(manifest(restore)["files"]), {PLANNER})

    def test_reject_missing_or_changed_file(self):
        set_stats_backup(True)
        record(self.today, "timeline", 200)
        target = snapshot(self.now, automatic=True)
        (target / STATS).rename(target / "changed")
        self.assertEqual(backup_status(self.now)["state"], "unknown")
        for missing in (True, False):
            if not missing:
                (target / STATS).write_bytes(b"damaged")
            with self.assertRaises(CommandError):
                call_command("restore_copy", str(target), str(self.data / "copy"))
            self.assertFalse((self.data / "copy").exists())

    def test_low_disk_space(self):
        with patch("planner.snapshots.shutil.disk_usage") as usage:
            usage.return_value.free = 1
            with self.assertRaises(CommandError):
                snapshot(self.now, automatic=True)
        self.assertFalse(list((self.data / "backups").iterdir()))

    def test_broken_source_not_published(self):
        set_stats_backup(True)
        self.stats.write_bytes(b"broken")
        with self.assertRaises(sqlite3.DatabaseError):
            snapshot(self.now, automatic=True)
        self.assertEqual(backup_status(self.now)["state"], "pending")
        self.assertFalse(list((self.data / "backups").iterdir()))
