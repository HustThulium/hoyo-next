"""Visibility, time precision and ordering shared by the HTML and v1 API."""
from urllib.parse import urlsplit

from django.conf import settings
from django.db.models import F, Q
from django.http import HttpResponseNotFound

from .models import End, Event


class PrivateAdmin:
    """In the private deployment only serve admin on the loopback tunnel host."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if settings.PRIVATE_ADMIN and request.path_info.startswith("/hoyo_next/admin"):
            if request.get_host().split(":", 1)[0] != "127.0.0.1":
                return HttpResponseNotFound()
            request.hoyo_production = True
        return self.get_response(request)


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


def game_scope(events, selected, shared):
    if selected:
        scope = Q(game_id__in=selected)
        return events.filter(scope | Q(game=None) if shared else scope)
    return events if shared else events.exclude(game=None)


def ongoing_at(now):
    started = Q(day__lt=now.date()) | Q(day=now.date(), clock__isnull=False, clock__lte=now.time())
    interval = Q(end_day__isnull=False) | ~Q(end_mode=End.MANUAL)
    running = Q(end_day__gt=now.date()) | Q(end_day=None) | (
        Q(end_day=now.date()) & (Q(end_clock=None) | Q(end_clock__gt=now.time()))
    )
    return started & interval & running


def ordered(events, now):
    return (events.annotate(ongoing=ongoing_at(now))
            .select_related("kind").prefetch_related("tags").defer("note")
            .order_by("day", F("clock").asc(nulls_last=True), "pk"))
