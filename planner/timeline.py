"""Public timeline and its cookie-free feedback form."""
from datetime import date, datetime, time, timedelta
from itertools import groupby

from django.conf import settings
from django.db.models import Min
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from .feedback import submit
from .models import Game, Kind, Tag
from .public import (active_codes, game_scope, ordered, overlapping, public_link,
                     published_codes, published_events)


RANGES = {"7": "未来 7 天", "14": "未来 14 天", "42": "未来 6 周",
          "84": "未来 12 周", "all": "全部未来",
          "past7": "过去 7 天", "past14": "过去 14 天", "past42": "过去 6 周",
          "past84": "过去 12 周", "past": "全部历史", "custom": "自定义日期范围"}


def relative(days):
    if days < 0:
        return {-1: "昨天", -2: "前天"}.get(days, f"{-days} 天前")
    return {0: "今天", 1: "明天", 2: "后天"}.get(days, f"{days} 天后")


def available_codes(now, games, selected):
    # Only game selection applies. Never include future codes or sources in public HTML.
    published = published_codes(selected)
    next_change = published.filter(starts_at__gt=now).aggregate(start=Min("starts_at"))["start"]
    codes = list(active_codes(published, now))
    for code in codes:
        code.game = games[code.game_id]
        if code.expires_at:
            warning = code.expires_at - timedelta(hours=24)
            code.soon = warning < now
            change = code.expires_at if code.soon else warning
            if next_change is None or change < next_change:
                next_change = change
    return codes, next_change


def refresh_delay(now, events, code_change=None):
    """Seconds to the next visible change, using the server's Beijing clock."""
    today = now.date()
    target = datetime.combine(today + timedelta(days=1), time.min, now.tzinfo)
    if code_change:
        target = min(target, code_change)
    for event in events:
        for day, clock in ((event.day, event.clock), (event.finish_day, event.finish_clock)):
            if day == today and clock is not None and clock >= now.time():
                target = min(target, datetime.combine(today, clock, now.tzinfo))
    # Cross the boundary even when a point event is rendered at its exact start.
    return int((target - now).total_seconds()) + 1


@csrf_exempt  # No public CSRF cookie. submit verifies Origin and a non-simple request header.
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def timeline(request):
    if request.method == "POST":
        return submit(request)
    now = timezone.localtime()
    params = request.GET
    games = list(Game.objects.all())
    icons = settings.SITE.get("icons", {})
    chosen = set(params.getlist("game"))
    for game in games:
        icon = icons.get(game.name)
        game.icon = f"games/{icon}" if icon and (settings.BRANDING / "icons" / icon).is_file() else ""
        game.selected = str(game.pk) in chosen
    by_id = {g.pk: g for g in games}
    selected = [g.pk for g in games if g.selected]
    shared = params.get("shared") != "0"
    official = params.get("official") == "1"
    span = params.get("days", "42")
    if span not in RANGES:
        span = "42"
    kinds = list(Kind.objects.all())
    requested_types = set(params.getlist("type"))
    selected_types = [k.code for k in kinds if k.code in requested_types]
    today = now.date()
    past = span.startswith("past")
    custom = span == "custom"
    start, end = today - timedelta(days=41), today
    error = ""
    events = game_scope(published_events(), selected, shared)
    if custom:
        try:
            start, end = (date.fromisoformat(params.get(k, "")) for k in ("start", "end"))
            if start > end:
                error = "截止日期不能早于开始日期"
        except ValueError:
            error = "请选择有效的开始和截止日期"
        events = events.none() if error else overlapping(events, start, end)
    elif past:
        start = date.min if span == "past" else today - timedelta(days=int(span[4:]) - 1)
        events = overlapping(events, start, today)
    else:
        events = overlapping(events, today, date.max)
    # Keep tag choices stable across future presets, including all of today.
    tags = list(Tag.objects.filter(event__in=events).distinct())
    tag = next((t for t in tags if str(t.pk) == params.get("tag")), None)
    if span.isdecimal():
        events = events.filter(day__lt=today + timedelta(days=int(span)))
    if official:
        events = events.filter(official=True)
    if selected_types:
        events = events.filter(kind__code__in=selected_types)
    if tag:
        events = events.filter(tags=tag)

    active, dated = [], []
    events = ordered(events, now)
    if past or (custom and end <= today):
        events = events.reverse()
    for event in events:
        if event.game_id:
            event.game = by_id[event.game_id]
        event.public_link = public_link(event.link)
        if event.ongoing:
            active.append(event)
        else:
            # In a future preset, a past start can only match by ending today.
            event.show_finish = not (past or custom) and event.day < today
            event.display_day = event.finish_day if event.show_finish else event.day
            event.display_clock = event.finish_clock if event.show_finish else event.clock
            dated.append(event)
    active.sort(key=lambda e: (e.finish_day is None, e.finish_day, e.finish_clock is None, e.finish_clock))
    if any(e.show_finish for e in dated):
        dated.sort(key=lambda e: (e.display_day, e.display_clock is None, e.display_clock, e.pk))
    days = [{"date": day, "relative": relative((day - today).days), "events": list(rows)}
            for day, rows in groupby(dated, key=lambda e: e.display_day)]
    future = params.copy()
    if not tag:
        future.pop("tag", None)
    future["days"] = "all"
    for key in ("start", "end"):
        future.pop(key, None)
    codes, code_change = available_codes(now, by_id, selected)
    return render(request, "planner/timeline.html", {
        "past": past, "custom": custom, "range_error": error,
        "start": start if custom else today - timedelta(days=41), "end": end,
        "caption": "今天及以前" if past else "所选日期" if custom else "今天及以后",
        "codes": codes, "refresh_after": refresh_delay(now, events, code_change),
        "future_query": future.urlencode(),
        "site": settings.SITE, "today": now.date(), "games": games, "selected": selected,
        "kinds": kinds, "selected_types": selected_types, "tags": tags, "tag": tag, "official": official,
        "ranges": RANGES, "span": span, "shared": shared, "active": active,
        "days": days, "count": len(dated), "filtered": bool(
            selected or selected_types or tag or official or not shared or span != "42"),
    })
