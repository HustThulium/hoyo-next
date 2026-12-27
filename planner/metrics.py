"""Aggregate public requests after response generation, outside the planning DB."""
from collections import Counter
from contextlib import closing
from datetime import timedelta
import logging
import sqlite3
from time import monotonic

from django.conf import settings
from django.contrib import messages
from django.http import HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from .snapshots import backup_status, set_stats_backup, stats_backup_enabled
from .views import staff

log = logging.getLogger("hoyo.requests")
ROOT = "/hoyo_next/"
API = ROOT + "api/v1/"
ROUTES = {
    "timeline": "日程页面", "events": "日程列表", "events/next": "最近事件",
    "events/{id}": "事件详情", "codes": "兑换码", "games": "游戏列表", "types": "事件类型",
    "tags": "公开标签", "other": "其他 API 路径",
}
CREATE = """CREATE TABLE IF NOT EXISTS hits (
    day TEXT NOT NULL, route TEXT NOT NULL, status INTEGER NOT NULL, n INTEGER NOT NULL,
    PRIMARY KEY(day, route, status)) WITHOUT ROWID"""


def endpoint(request):
    if request.method in ("OPTIONS", "HEAD"):
        return None
    path = request.path_info
    if path == ROOT:
        return "timeline" if request.method == "GET" else None
    if not path.startswith(ROOT + "api/"):
        return None
    if path.startswith(API):
        name = path[len(API):]
        if name in ROUTES and name not in ("timeline", "other"):
            return name
        if name.startswith("events/") and name[7:] and "/" not in name[7:]:
            return "events/{id}"
    return "other"


def record(day, route, status, n=1):
    with closing(sqlite3.connect(settings.STATS_FILE, timeout=0.25)) as db, db:
        db.execute(CREATE)
        db.execute("INSERT INTO hits VALUES (?, ?, ?, ?) ON CONFLICT(day, route, status) "
                   "DO UPDATE SET n=n+excluded.n", (day.isoformat(), route, status, n))


class RequestCounts:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        route = endpoint(request)
        if not route or settings.STATS_FILE is None:
            return self.get_response(request)
        day = timezone.localdate()
        start = monotonic()
        response = self.get_response(request)
        elapsed = (monotonic() - start) * 1000
        try:
            record(day, route, response.status_code)
        except sqlite3.Error as exc:
            log.warning("counter_failed error=%s", type(exc).__name__)
        log.info("route=%s status=%d duration_ms=%.1f", route, response.status_code, elapsed)
        return response


def report(today, days):
    first = today - timedelta(days=days - 1)
    daily = {(first + timedelta(days=i)).isoformat(): Counter() for i in range(days)}
    routes = {name: Counter() for name in ROUTES}
    statuses = Counter()
    if settings.STATS_FILE and settings.STATS_FILE.exists():
        with closing(sqlite3.connect(settings.STATS_FILE, timeout=1)) as db:
            db.execute(CREATE)
            for day, route, status, n in db.execute(
                "SELECT day, route, status, n FROM hits WHERE day BETWEEN ? AND ?",
                (first.isoformat(), today.isoformat()),
            ):
                counts = routes.get(route, routes["other"])
                counts["total"] += n
                daily[day]["page" if route == "timeline" else "api"] += n
                statuses[status] += n
                if status >= 400:
                    daily[day]["errors"] += n
                    counts["errors"] += n
                if status == 304:
                    counts["cached"] += n
    pages = routes["timeline"]["total"]
    total = sum(statuses.values())
    errors = sum(n for code, n in statuses.items() if code >= 400)
    peak = max(1, max(max(row["page"], row["api"]) for row in daily.values()))
    trend = []
    for day, row in daily.items():
        trend.append({"date": day, "page": row["page"], "api": row["api"], "errors": row["errors"],
                      "p_height": round(row["page"] / peak * 100, 2),
                      "a_height": round(row["api"] / peak * 100, 2)})
    endpoints = [
        {"name": name, "label": ROUTES[name], "total": row["total"], "errors": row["errors"],
         "cached": row["cached"]}
        for name, row in routes.items() if name != "other" or row["total"]
    ]
    return {
        "first": first, "today": today, "pages": pages, "api": total - pages,
        "errors": errors, "limited": statuses[429], "peak": peak, "total": total,
        "trend": trend, "endpoints": endpoints, "codes": sorted(statuses.items()),
    }


@staff
@require_http_methods(["GET", "HEAD", "POST"])
def dashboard(request):
    span = request.GET.get("days", "7")
    days = int(span) if span in ("7", "30", "90") else 7
    if request.method == "POST":
        value = request.POST.get("backup_stats")
        if value not in ("0", "1"):
            return HttpResponseBadRequest("备份选项无效。")
        try:
            set_stats_backup(value == "1")
        except OSError:
            messages.error(request, "设置保存失败，请检查数据卷权限和剩余空间。")
        return redirect(f"{request.path}?days={days}#backup")
    now = timezone.localtime()
    context = {"heading": "访问统计", "span": days, "ranges": (7, 30, 90),
               "backup": backup_status(now), "hour": settings.BACKUP_HOUR}
    try:
        context["backup_stats"] = stats_backup_enabled()
    except OSError:
        context["backup_setting_error"] = True
    try:
        context.update(report(now.date(), days))
    except (OSError, sqlite3.Error):
        log.warning("report_unavailable")
        context["unavailable"] = True
    return render(request, "planner/stats.html", context)
