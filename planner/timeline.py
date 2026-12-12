"""Read-only timeline. Only use explicitly published event fields in the public UI."""
from datetime import datetime, time, timedelta
from itertools import groupby

from django.conf import settings
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from .models import Game, Kind, Tag
from .public import current_and_upcoming, game_scope, ordered, public_link, published_events


RANGES = {"7": "未来 7 天", "14": "未来 14 天", "42": "未来 6 周",
          "84": "未来 12 周", "all": "全部未来"}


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
    requested_types = set(params.getlist("type"))
    selected_types = [k.code for k in kinds if k.code in requested_types]
    events = current_and_upcoming(published_events(), now)
    events = game_scope(events, selected, shared)
    # Keep the tag list stable while changing the range, type or confirmation filter.
    tags = list(Tag.objects.filter(event__in=events).distinct())
    tag = next((t for t in tags if str(t.pk) == params.get("tag")), None)
    if span != "all":
        events = events.filter(day__lt=now.date() + timedelta(days=int(span)))
    if official:
        events = events.filter(official=True)
    if selected_types:
        events = events.filter(kind__code__in=selected_types)
    if tag:
        events = events.filter(tags=tag)

    active, upcoming = [], []
    events = ordered(events, now)
    for event in events:
        if event.game_id:
            event.game = by_id[event.game_id]
        event.public_link = public_link(event.link)
        if event.ongoing:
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
        "kinds": kinds, "selected_types": selected_types, "tags": tags, "tag": tag, "official": official,
        "ranges": RANGES, "span": span, "shared": shared, "active": active,
        "days": days, "count": len(upcoming), "filtered": bool(
            selected or selected_types or tag or official or not shared or span != "42"),
    })
