"""HoYo Next public API v1. Only fields listed by the response schemas leave the app."""
from datetime import date, datetime, timedelta
import re
from typing import Annotated, Literal

from django.conf import settings
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_safe
from ninja import Field, NinjaAPI, Query, Schema
from ninja.errors import HttpError, ValidationError
from ninja.openapi.docs import Swagger
from ninja.renderers import JSONRenderer

from .models import End, Game, Kind, Tag
from .public import (active_codes, current_and_upcoming, game_scope, ongoing_at, ordered,
                     overlapping, public_link, published_codes, published_events)


class PublicJSON(JSONRenderer):
    json_dumps_params = {"ensure_ascii": False}


api = NinjaAPI(
    title="HoYo Next · 米游日程", version="1.0.0", urls_namespace="public",
    renderer=PublicJSON(),
    docs_url="/docs/swagger/", openapi_url="/openapi.json",
    docs=Swagger(settings={"validatorUrl": None, "displayRequestDuration": True}),
    description=(
        "免密钥，只读。日期和时刻均为北京时间。仅返回已发布、未取消、未移入回收站的事件。"
        "日程默认包含通用事件。兑换码仅返回当前可用的条目。允许跨域 GET，支持 If-None-Match 和 304。"
        "限流时请根据 Retry-After 等待后重试。"
    ),
)

Id = Annotated[int, Field(ge=1, le=9223372036854775807)]
Source = Literal["confirmed", "predicted"]


class Error(Schema):
    detail: str


class Named(Schema):
    id: int
    name: str


class EventType(Named):
    code: str


class PublicEvent(Schema):
    id: int = Field(description="稳定事件 ID，改期后不变")
    title: str
    game: Named | None = Field(description="通用事件为 null")
    type: EventType
    version: str | None = Field(description="仅版更事件提供版本号")
    start_date: date
    start_time: str | None = Field(description="HH:MM，仅确定日期时为 null")
    end_date: date | None
    end_time: str | None = Field(description="HH:MM，缺少结束日或时刻时为 null")
    end_pending: bool = Field(description="仍在等待关联排期推算结束日")
    timezone: str
    ongoing: bool = Field(description="在请求时刻是否正在进行")
    characters: list[str]
    tags: list[Named]
    source: Source
    link: str | None = Field(description="公开公告链接")
    cancelled: bool = Field(description="v1 排除已取消事件，此值始终为 false")
    updated_at: datetime = Field(description="日程最后修改时间，含时区偏移")


class PublicCode(Schema):
    id: int = Field(description="兑换码记录 ID")
    game: Named
    code: str = Field(description="兑换码原文，保留大小写")
    reward: str | None = Field(description="兑换内容，未填写时为 null")
    restrictions: str | None = Field(description="使用限制，未填写时为 null")
    starts_at: datetime | None = Field(description="生效时间，含该时刻。null 表示发布即生效")
    expires_at: datetime | None = Field(description="失效时间，不含该时刻。null 表示有效期未知")
    expiry_date_only: bool = Field(description="仅指定失效日期时为 true，此时 expires_at 是次日北京时间零点")
    updated_at: datetime = Field(description="记录最后修改时间，含时区偏移")


class CodePage(Schema):
    items: list[PublicCode]
    total: int = Field(description="本次筛选命中的总条数，分页前")
    limit: int
    offset: int
    timezone: str


class EventPage(Schema):
    items: list[PublicEvent]
    total: int = Field(description="本次筛选命中的总条数，分页前")
    limit: int
    offset: int
    start: date
    end: date = Field(description="查询结束日期，含当日")
    timezone: str


class GameFilter(Schema):
    game: list[Id] = Field(default_factory=list, max_length=32, description="游戏 ID，重复传参为多选")


class CodeFilters(GameFilter):
    limit: int = Field(50, ge=1, le=100, description="每页条数")
    offset: int = Field(0, ge=0, le=1000000, description="跳过条数")


class Filters(GameFilter):
    shared: bool = Field(True, description="是否同时包含通用事件，0 排除")
    type: str | None = Field(None, max_length=50, description="事件类型标识，如 pool")
    tag: Id | None = Field(None, description="标签 ID")
    source: Source | None = Field(None, description="confirmed 已确认，predicted 预测")
    official: bool = Field(False, description="与前台相同，1 仅看已确认，0 不限")
    days: int | None = Field(None, ge=1, le=366, description="含起始日在内的天数，不能与 end 同用")


class Window(Filters):
    start: date | None = Field(None, description="起始日 YYYY-MM-DD，显式查询包含当日已过事件")
    end: date | None = Field(None, description="截止日 YYYY-MM-DD，含当日，最多 366 天")
    limit: int = Field(50, ge=1, le=100, description="每页条数")
    offset: int = Field(0, ge=0, le=1000000, description="跳过条数")


class Next(Filters):
    limit: int = Field(1, ge=1, le=100, description="最多返回几条即将开始的事件")


@api.exception_handler(ValidationError)
def validation_error(request, exc):
    fields = sorted({str(part) for error in exc.errors for part in error.get("loc", ())[1:]
                     if isinstance(part, str)})
    return api.create_response(request, {"detail": "参数格式或范围有误：" + "、".join(fields)}, status=422)


def check_params(request, allowed=()):
    for name, values in request.GET.lists():
        if name not in allowed or (name != "game" and len(values) != 1):
            raise HttpError(422, "存在未支持或重复的参数，仅 game 可重复传入。")
        if name in ("start", "end") and not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", values[0]):
            raise HttpError(422, "请使用 YYYY-MM-DD 格式的日期。")


def serialize(e):
    return {
        "id": e.pk, "title": e.title, "game": e.game, "type": e.kind, "version": e.version or None,
        "start_date": e.day, "start_time": e.clock.strftime("%H:%M") if e.clock else None,
        "end_date": e.finish_day,
        "end_time": e.finish_clock.strftime("%H:%M") if e.finish_day and e.finish_clock else None,
        "end_pending": e.finish_day is None and (e.auto_end or e.end_mode != End.MANUAL),
        "timezone": settings.TIME_ZONE, "ongoing": e.ongoing,
        "characters": e.characters, "tags": list(e.tags.all()),
        "source": "confirmed" if e.official else "predicted", "link": public_link(e.link) or None,
        "cancelled": e.cancelled, "updated_at": timezone.localtime(max(e.updated_at, e.finish_updated or e.updated_at)),
    }


def event_page(request, params, *, nearest=False):
    check_params(request, type(params).model_fields)
    now = timezone.localtime()
    start = getattr(params, "start", None) or now.date()
    end = getattr(params, "end", None)
    if end and params.days:
        raise HttpError(422, "end 与 days 不能同时使用。")
    if not end:
        try:
            end = start + timedelta(days=(params.days or (366 if nearest else 42)) - 1)
        except OverflowError:
            raise HttpError(422, "截止日超出有效日期范围。")
    if not 0 <= (end - start).days < 366:
        raise HttpError(422, "截止日不能早于起始日，含首尾最多 366 天。")
    if params.official and params.source == "predicted":
        raise HttpError(422, "仅看已确认与预测筛选不能同时使用。")

    events = game_scope(published_events(), params.game, params.shared)
    if getattr(params, "start", None) or getattr(params, "end", None):
        # Calendar interval intersection, including pools opened before the window.
        events = overlapping(events, start, end)
    else:
        events = current_and_upcoming(events, now).filter(day__lte=end)
    if nearest:
        events = events.exclude(ongoing_at(now))
    if params.type is not None:
        events = events.filter(kind__code=params.type)
    if params.tag:
        events = events.filter(tags=params.tag)
    if params.source or params.official:
        events = events.filter(official=params.source != "predicted")
    offset = getattr(params, "offset", 0)
    rows = ordered(events, now).select_related("game")[offset:offset + params.limit]
    return {"total": events.count(), "start": start, "end": end, "timezone": settings.TIME_ZONE,
            "limit": params.limit, "offset": offset, "items": [serialize(e) for e in rows]}


errors = {422: Error, 429: Error, 503: Error}


@api.get("/api/v1/events", response={200: EventPage, **errors}, tags=["日程"], summary="查询事件列表")
def list_events(request, filters: Query[Window]):
    """默认返回今天起 42 天内尚未开始及进行中的日程。显式给出 start 或 end 时按自然日相交查询，可查历史。
    按开始日期、时刻、ID 排序，同日无时刻项排在最后。"""
    return event_page(request, filters)


@api.get("/api/v1/events/next", response={200: EventPage, **errors}, tags=["日程"], summary="最近将开始的事件")
def next_events(request, filters: Query[Next]):
    """默认在今天起 366 天内取最近 1 条，不含进行中。当天未指定时刻的事件保留。无匹配时 items 为空。"""
    return event_page(request, filters, nearest=True)


@api.get("/api/v1/events/{id}", response={200: PublicEvent, 404: Error, **errors}, tags=["日程"], summary="按 ID 查询单条事件")
def event_detail(request, id: Id):
    """已发布的历史事件也可读取。未发布、已撤回或不存在的 ID 统一返回 404。"""
    check_params(request)
    event = ordered(published_events(), timezone.localtime()).select_related("game").filter(pk=id).first()
    if not event:
        raise HttpError(404, "未找到公开资源。")
    return serialize(event)


@api.get("/api/v1/codes", response={200: CodePage, **errors}, tags=["兑换码"], summary="查询当前可用的兑换码")
def list_codes(request, filters: Query[CodeFilters]):
    """仅返回已发布、已生效且未过期的兑换码。按失效时间升序，未知在后，同一时刻按创建时间和 ID 降序。
    不传 game 查询全部游戏，可重复传入多个游戏 ID。时间包含北京时间偏移。无匹配时 items 为空。"""
    check_params(request, CodeFilters.model_fields)
    codes = active_codes(published_codes(filters.game), timezone.localtime())
    rows = codes.select_related("game").defer("copy_key")[filters.offset:filters.offset + filters.limit]
    return {
        "total": codes.count(), "limit": filters.limit, "offset": filters.offset, "timezone": settings.TIME_ZONE,
        "items": [{
            "id": row.pk, "game": row.game, "code": row.code, "reward": row.reward or None,
            "restrictions": row.restrictions or None,
            "starts_at": timezone.localtime(row.starts_at) if row.starts_at else None,
            "expires_at": timezone.localtime(row.expires_at) if row.expires_at else None,
            "expiry_date_only": row.date_only, "updated_at": timezone.localtime(row.updated_at),
        } for row in rows],
    }


@api.get("/api/v1/games", response={200: list[Named], **errors}, tags=["字典"], summary="游戏列表")
def games(request):
    check_params(request)
    return list(Game.objects.all())


@api.get("/api/v1/types", response={200: list[EventType], **errors}, tags=["字典"], summary="事件类型")
def types(request):
    check_params(request)
    return list(Kind.objects.all())


def public_tags():
    return Tag.objects.filter(event__in=published_events()).distinct()


@api.get("/api/v1/tags", response={200: list[Named], **errors}, tags=["字典"], summary="公开标签")
def tags(request):
    """仅列出已发布日程使用的标签，含历史记录。"""
    check_params(request)
    return list(public_tags())


@require_safe
def docs(request):
    return render(request, "planner/docs.html", {
        "games": Game.objects.all(), "types": Kind.objects.all(), "tags": public_tags(),
        "rate": settings.API_RATE_LIMIT,
    })
