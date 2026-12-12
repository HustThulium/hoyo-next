"""Read-only timeline. Only use explicitly published event fields in the public UI."""
from datetime import datetime, time, timedelta
from itertools import groupby
from urllib.parse import urlsplit

from django.conf import settings
from django.db.models import F, Q
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from .models import End, Event, Game, Kind, Tag


RANGES = {"7": "未来 7 天", "14": "未来 14 天", "42": "未来 6 周",
          "84": "未来 12 周", "all": "全部未来"}


def published_events():
    return Event.objects.filter(published=True, cancelled=False)


def current_and_upcoming(events, now):
    today, clock = now.date(), now.time()
    # Intervals can overlap the start of the window. Date-only ends are inclusive.
    open_end = Q(end_day__gt=today) | (
        Q(end_day=today) & (Q(end_clock__isnull=True) | Q(end_clock__gt=clock))
    )
    waiting = Q(end_day=None) & ~Q(end_mode=End.MANUAL)
    upcoming = Q(day__gt=today) | (Q(day=today) & (Q(clock=None) | Q(clock__gte=clock)))
    return events.filter(open_end | waiting | (Q(end_day=None) & upcoming))


def public_link(value):
    try:
        url = urlsplit(value)
        if url.scheme in ("http", "https") and url.hostname:
            return value
    except ValueError:
        pass
    return ""


def relative(days):
    return {0: "今天", 1: "明天", 2: "后天"}.get(days, f"{days} 天后")


def refresh_delay(now, events):
    """Seconds to the next visible change, using the server's Beijing clock."""
    today = now.date()
    target = datetime.combine(today + timedelta(days=1), time.min, now.tzinfo)
    for event in events:
        for day, clock in ((event.day, event.clock), (event.end_day, event.end_clock)):
            if day == today and clock is not None and clock >= now.time():
                target = min(target, datetime.combine(today, clock, now.tzinfo))
    # Cross the boundary even when a point event is rendered at its exact start.
    return int((target - now).total_seconds()) + 1


@never_cache
@require_safe
def timeline(request):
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
    kind = next((k for k in kinds if k.code == params.get("type")), None)
    events = current_and_upcoming(published_events(), now)
    if selected:
        scope = Q(game_id__in=selected)
        events = events.filter(scope | Q(game=None) if shared else scope)
    elif not shared:
        events = events.exclude(game=None)
    # Keep the tag list stable while changing the range, type or confirmation filter.
    tags = list(Tag.objects.filter(event__in=events).distinct())
    tag = next((t for t in tags if str(t.pk) == params.get("tag")), None)
    if span != "all":
        events = events.filter(day__lt=now.date() + timedelta(days=int(span)))
    if official:
        events = events.filter(official=True)
    if kind:
        events = events.filter(kind=kind)
    if tag:
        events = events.filter(tags=tag)

    active, upcoming = [], []
    events = events.select_related("kind").prefetch_related("tags").defer("note").order_by(
        "day", F("clock").asc(nulls_last=True), "pk")
    for event in events:
        if event.game_id:
            event.game = by_id[event.game_id]
        event.public_link = public_link(event.link)
        started = event.day < now.date() or (
            event.day == now.date() and event.clock is not None and event.clock <= now.time())
        if started and (event.end_day or event.end_mode != End.MANUAL):
            active.append(event)
        else:
            upcoming.append(event)
    active.sort(key=lambda e: (e.end_day is None, e.end_day, e.end_clock is None, e.end_clock))
    days = [{"date": day, "relative": relative((day - now.date()).days), "events": list(rows)}
            for day, rows in groupby(upcoming, key=lambda e: e.day)]
    future = params.copy()
    if not tag:
        future.pop("tag", None)
    future["days"] = "all"
    return render(request, "planner/timeline.html", {
        "refresh_after": refresh_delay(now, events),
        "future_query": future.urlencode(),
        "site": settings.SITE, "today": now.date(), "games": games, "selected": selected,
        "kinds": kinds, "kind": kind, "tags": tags, "tag": tag, "official": official,
        "ranges": RANGES, "span": span, "shared": shared, "active": active,
        "days": days, "count": len(upcoming), "filtered": bool(
            selected or kind or tag or official or not shared or span != "42"),
    })
