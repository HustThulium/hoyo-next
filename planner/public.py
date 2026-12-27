"""Visibility, time precision and ordering shared by the HTML and v1 API."""
from urllib.parse import urlsplit

from django.conf import settings
from django.db.models import Case, F, FilteredRelation, Q, When
from django.http import HttpResponseNotFound

from .models import End, Event, RedeemCode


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


def published_codes(selected):
    codes = RedeemCode.objects.filter(status=RedeemCode.Status.PUBLISHED).defer("source")
    return codes.filter(game_id__in=selected) if selected else codes


def active_codes(published, now):
    """Use the same half-open validity window and stable order for HTML and API."""
    return published.filter(
        Q(starts_at=None) | Q(starts_at__lte=now), Q(expires_at=None) | Q(expires_at__gt=now),
    ).order_by(F("expires_at").asc(nulls_last=True), "-created_at", "-pk")


def published_events():
    # Join only the direct public successor, independent of the visitor's
    # filters. Apply this scope *before* range, tag, count and paging queries.
    automatic = ~Q(version="") & Q(end_mode=End.MANUAL, end_day=None)
    return Event.objects.filter(published=True, cancelled=False).alias(
        successor=FilteredRelation("children", condition=Q(
            children__version__gt="", children__published=True,
            children__cancelled=False, children__removal__isnull=True,
            children__game_id=F("game_id"))),
    ).annotate(
        auto_end=automatic,
        finish_day=Case(When(automatic, then=F("successor__day")), default=F("end_day")),
        finish_clock=Case(When(automatic, then=F("successor__clock")), default=F("end_clock")),
        finish_updated=Case(When(automatic, then=F("successor__updated_at"))),
    )


def pending_end():
    return Q(finish_day=None) & (Q(auto_end=True) | ~Q(end_mode=End.MANUAL))


def overlapping(events, start, end):
    return events.filter(day__lte=end).filter(
        Q(day__gte=start) | Q(finish_day__gte=start) | pending_end())


def still_open(now):
    future_end = Q(finish_day__gt=now.date()) | (
        Q(finish_day=now.date()) & (Q(finish_clock=None) | Q(finish_clock__gt=now.time()))
    )
    return (Q(finish_day__isnull=False) & future_end) | pending_end()


def current_and_upcoming(events, now):
    today, clock = now.date(), now.time()
    upcoming = Q(day__gt=today) | (Q(day=today) & (Q(clock=None) | Q(clock__gte=clock)))
    return events.filter(still_open(now) | (Q(finish_day=None) & upcoming))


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
    return started & still_open(now)


def ordered(events, now):
    return (events.annotate(ongoing=ongoing_at(now))
            .select_related("kind").prefetch_related("tags").defer("note")
            .order_by("day", F("clock").asc(nulls_last=True), "pk"))
