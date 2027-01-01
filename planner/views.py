import hashlib
import json
import os
from datetime import date, datetime, time, timedelta
from functools import wraps

from django import forms
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth import get_user_model, login
from django.contrib.auth.forms import UserCreationForm
from django.core import signing
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import F
from django.http import Http404, JsonResponse, QueryDict
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.timezone import get_default_timezone, localdate, now
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from . import history, schedule
from .forms import (BulkForm, EventForm, ExtendForm, GenerateForm, MergeForm, ReleasesForm,
                    copy_initial, increment_version)
from .models import ChangeBatch, End, Event, Feedback, Game, Kind, Rule, Tag


def needs_setup():
    return os.getenv("HOYO_SETUP") == "1" and not get_user_model().objects.exists()


@never_cache
@transaction.atomic
def setup(request):
    if not needs_setup():
        return redirect("board")
    form = UserCreationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save(commit=False)
        user.is_staff = user.is_superuser = True
        user.save()
        login(request, user)
        return redirect("board")
    return render(request, "planner/setup.html", {"form": form})


def staff(view):
    @never_cache
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if needs_setup():
            return redirect("setup")
        request.pending_feedback = Feedback.objects.filter(handled=False).count
        route = request.resolver_match.url_name
        if route in ("code_new", "code_edit", "codes"):
            request.workspace = "codes"
        elif route in ("inbox", "stats"):
            request.workspace = route
        else:
            request.workspace = "board"
        return staff_member_required(view)(request, *args, **kwargs)
    return wrapper


def context(request, event=None):
    games = list(Game.objects.order_by("pk"))
    if event is not None:
        game = event.game
    elif request.GET.get("game") == "shared":
        game = None
    elif "game" in request.GET:
        game = next((g for g in games if str(g.pk) == request.GET["game"]), None)
        if not game:
            raise Http404
    else:
        game = games[0] if games else None
    return {"games": games, "game": game, "scope": game.pk if game else "shared"}


def comparison(events, selected):
    references = [event for event in events if not event.cancelled]
    if not references:
        return {}
    today = localdate()
    reference = next((e for e in references if str(e.pk) == selected), None)
    if not reference:
        reference = min(references, key=lambda e: abs((e.day - today).days))
    # Take the closest release on each side for every game, including any same-day releases.
    nearest = {}
    releases = Event.objects.filter(cancelled=False, game__isnull=False).exclude(
        version="").select_related("game").order_by("day", "pk")
    for release in releases:
        delta = (release.day - reference.day).days
        key = (release.game_id, "before" if delta < 0 else "after" if delta > 0 else release.pk)
        if delta > 0 and key in nearest:
            continue
        release.relative = f"早 {-delta} 天" if delta < 0 else f"晚 {delta} 天" if delta else "同日"
        nearest[key] = release
    timeline = sorted([reference, *nearest.values()], key=lambda e: (e.day, e.game_id or 0, e.pk))
    return {"references": references, "reference": reference, "timeline": timeline}


def board_groups(events, following):
    # A later release references the preceding one for dates, but owns its own group.
    series = {e.series: e.pk for e in events if e.series and not e.source_id}
    groups = {}
    for e in events:
        if e.rule_id:
            key = e.source_id
            if e.end_mode == End.NEXT:
                e.next_release = following.get(key)
        elif e.series:
            key = series.get(e.series, e.pk)
        else:
            key = e.pk
        groups.setdefault(key, []).append(e)
    result = []
    for e in events:
        if e.pk in groups:
            rows = [e] + [child for child in groups[e.pk] if child.pk != e.pk]
            result.append({"head": e, "rows": rows, "count": len(rows)-1})
    return result


def expiration_time(event, following=None):
    """A date with no clock stays current through the end of that local day."""
    day, clock = event.finish(following)
    if not day:
        if event.follows_release or event.end_mode != End.MANUAL:
            return None
        day, clock = event.day, event.clock
    deadline = datetime.combine(day, clock or time.min, tzinfo=get_default_timezone())
    if clock is None:
        if day == date.max:
            return None
        deadline += timedelta(days=1)
    return deadline


def removed_roots():
    return Event.all_objects.filter(pk=F("removal__root_id")).select_related("removal", "game")


@staff
def recycle_bin(request):
    return render(request, "planner/bin.html", {
        "removed": removed_roots().order_by("-removal__created_at"),
        "heading": "回收站",
    })


@staff
def journal(request):
    batches = ChangeBatch.objects.select_related("reversal").order_by("-pk")
    page = Paginator(batches, 20).get_page(request.GET.get("page"))
    games = dict(Game.objects.values_list("pk", "name"))
    for batch in page:
        first = next(iter(batch.after.values()))
        batch.scope = "跨游戏" if batch.merged else games.get(first["game_id"], "通用事件")
        batch.title = first["title"]
    return render(request, "planner/journal.html", {"page": page, "heading": "修改历史"})


@staff
@transaction.atomic
def batch_detail(request, pk):
    batch = get_object_or_404(ChangeBatch, pk=pk)
    ctx = {"batch": batch, "details": list(history.details(batch)), "heading": "变更详情"}
    if batch.undo_of_id or hasattr(batch, "reversal"):
        ctx["blocked"] = "这是撤销操作的记录。" if batch.undo_of_id else "该批次已撤销。"
    else:
        current = history.capture()
        try:
            # Exercise the exact same constraints in preview and commit.
            with transaction.atomic():
                if request.method == "POST":
                    if signing.loads(request.POST.get("confirm", ""), salt="undo", max_age=900) != pk:
                        raise ValidationError("批次不匹配，请重新打开详情。")
                history.undo(batch, current)
                if request.method == "POST":
                    history.record(f"撤销 #{pk} · {batch.label}", current, undo_of=batch)
                    messages.success(request, f"已撤销第 {pk} 批修改。")
                    return redirect("journal")
                transaction.set_rollback(True)
                ctx["token"] = signing.dumps(pk, salt="undo")
        except ValidationError as exc:
            ctx["blocked"] = "；".join(exc.messages)
        except signing.BadSignature:
            ctx["blocked"] = "确认已过期，请重新打开详情。"
        except IntegrityError:
            ctx["blocked"] = "原版本号、模板或关联位置已被占用，无法撤销。"
    return render(request, "planner/batch.html", ctx)


@staff
def board(request):
    ctx = context(request)
    events = Event.objects.filter(game=ctx["game"]).select_related("kind", "source").prefetch_related(
        "tags").order_by("day", "clock", "pk")
    current = now()
    ctx["versions"] = [e for e in events if e.version]
    following = {e.source_id: e for e in ctx["versions"]}
    for event in events:
        successor = following.get(event.pk)
        if event.follows_release and successor and not successor.cancelled:
            event.next_release = successor
        event.finish_day, event.finish_clock = event.finish(successor)
        event.expiry = expiration_time(event, successor)
        event.expired = event.expiry is not None and event.expiry <= current
    for e in ctx["versions"]:
        e.duration = following[e.pk].offset if e.pk in following else None
    if ctx["versions"]:
        last = ctx["versions"][-1]
        ctx.update(last=last, suggestion=increment_version(last.version))
    ctx["events"] = events
    today = localdate(current)
    ctx["soon"] = [e for e in events if not e.cancelled and not e.expired
                   and today <= e.day < today + timedelta(days=7)]
    ctx["pending"] = [e for e in ctx["soon"] if not e.official]
    horizon = max((e.day for e in ctx["versions"] if not e.cancelled), default=None)
    ctx["short_schedule"] = bool(ctx["versions"] and (not horizon or horizon < today + timedelta(days=42)))
    ctx["horizon"] = horizon
    ctx["bin_count"] = removed_roots().count()
    ctx["groups"] = board_groups(events, following)
    if not ctx["game"]:
        ctx.update(comparison(events, request.GET.get("ref")))
    return render(request, "planner/board.html", ctx)


@staff
@require_POST
@transaction.atomic
def status(request, game_id):
    """Apply only explicit boolean values. Validate every row before changing any."""
    invalid = JsonResponse({"error": "请选择事件并指定要设置的状态。"}, status=400)
    try:
        body = json.loads(request.body)
    except (ValueError, UnicodeError):
        return invalid
    if not isinstance(body, dict) or body.keys() != {"revisions", "changes"}:
        return invalid
    revisions, changes = body["revisions"], body["changes"]
    if (not isinstance(changes, dict) or not changes or changes.keys() - {"official", "published"}
            or any(type(v) is not bool for v in changes.values())
            or not isinstance(revisions, dict) or not revisions
            or any(not k.isascii() or not k.isdecimal() or len(k) > 18 for k in revisions)):
        return invalid
    events = list(Event.objects.filter(game_id=game_id, cancelled=False,
                                       pk__in=revisions.keys()).prefetch_related("tags"))
    if len(events) != len(revisions) or any(
        e.updated_at.isoformat() != revisions.get(str(e.pk)) for e in events
    ):
        return JsonResponse({"error": "所选事件已变化或不可编辑。本次未保存，请刷新列表。"}, status=409)

    original = history.capture(events)
    results = []
    for e in events:
        was_official = e.official
        changed = any(getattr(e, field) != value for field, value in changes.items())
        if changed:
            for field, value in changes.items():
                setattr(e, field, value)
            schedule.apply_announcement_lock(e, was_official)
            e.save(update_fields=["official", "published", "locked", "end_locked", "updated_at"])
        results.append({
            "id": e.pk, "revision": e.updated_at.isoformat(), "changed": changed,
            "official": e.official, "published": e.published, "announcementChanged": e.official != was_official,
            "locked": e.locked, "endLocked": e.end_locked,
        })
    batch = history.record("批量设置状态" if len(events) > 1 else "切换状态", original, events=events)
    return JsonResponse({"events": results, "batch": batch.pk if batch else None})


def snapshot(game):
    events = Event.objects.filter(game=game).order_by("id").prefetch_related("tags")
    return {e.pk: e for e in events}


def fingerprint(game):
    state = [list(query.order_by("pk").values()) for query in (
        Event.objects.filter(game=game), Rule.objects.filter(game=game),
        Event.tags.through.objects.filter(event__game=game), Tag.objects.all(),
    )]
    return hashlib.sha256(json.dumps(state, default=str, sort_keys=True).encode()).hexdigest()


def format_date(day, clock):
    if not day:
        return "待定"
    return str(day) + (clock.strftime(" %H:%M") if clock else "")


def dates(event, following=None):
    start = format_date(event.day, event.clock)
    if event.end_day or event.follows_release or event.end_mode != End.MANUAL:
        return start + " 至 " + format_date(*event.finish(following))
    return start


def template_diff(before, after):
    # Dates alone don't reveal a change of anchor or a clock on a pending end.
    if before.offset != after.offset:
        yield f"开始偏移 {before.offset:+d} 天 → {after.offset:+d} 天"
    if before.end_mode != after.end_mode:
        yield f"结束依据 {before.get_end_mode_display()} → {after.get_end_mode_display()}"
    if before.end_offset != after.end_offset:
        yield f"结束偏移 {before.end_offset:+d} 天 → {after.end_offset:+d} 天"
    if before.end_clock != after.end_clock and (not before.end_day or not after.end_day):
        old = before.end_clock.strftime("%H:%M") if before.end_clock else "无"
        new = after.end_clock.strftime("%H:%M") if after.end_clock else "无"
        yield f"结束时刻 {old} → {new}"


def mutate(action, event, game, data):
    notices, unlocked = [], set()
    if action == "versions":
        schedule.releases(game, data["anchor"], data["rows"], data["clock"])
    elif action == "extend":
        schedule.extend_release(event, data)
    elif action == "generate":
        notices = schedule.generate(data["selected"], data["rules"], overwrite=data["overwrite"])
    elif action in ("new", "copy"):
        schedule.create_events(game, data)
    elif action == "bulk":
        schedule.bulk_edit(data["rows"], data)
    elif action == "edit":
        unlocked = schedule.edit(event, data)
    elif action == "cancel":
        event.cancelled = not event.cancelled
        event.save()
    elif action == "trash":
        schedule.move_to_bin(event)
    elif action == "restore":
        schedule.restore_from_bin(event)
    return notices, unlocked


def merge_tags(data):
    source, target = data["source_tag"], data["target_tag"]
    rows = Event.all_objects.filter(tags=source).select_related("game").prefetch_related("tags")
    changes = []
    for item in rows:
        old = [t.name for t in item.tags.all()]
        names = list(dict.fromkeys(target.name if n == source.name else n for n in old))
        if len("，".join(names)) > 300:
            raise ValidationError(f"「{item.title}」合并后标签总长将超过 300 字。")
        item.tags.add(target)
        item.save(update_fields=["updated_at"])
        scope = str(item.game or "通用事件")
        if item.removal_id:
            scope += " · 回收站"
        changes.append({"event": item, "old": "、".join(old), "new": "、".join(names), "status": scope})
    if not changes:
        raise ValidationError("原标签没有关联事件，无需合并。")
    source.delete()
    return changes, []


def changeset(action, game, event, data):
    if action == "merge":
        return merge_tags(data)
    old = snapshot(game)
    notices, unlocked = mutate(action, event, game, data)
    predecessor = event.source_id if action in ("trash", "restore") and event.version else None
    shifted = {e.pk for e in data["rows"]} if action == "bulk" and data["shift"] else set()
    notices.extend(schedule.recalculate(game, old, unlocked, predecessor, shifted))
    changes = []
    current = snapshot(game)
    old_next = {e.source_id: e for e in old.values() if e.version}
    new_next = {e.source_id: e for e in current.values() if e.version}
    for key, previous in old.items():
        if key not in current:
            original_dates = dates(previous, old_next.get(key))
            changes.append({"event": previous, "old": original_dates, "new": original_dates,
                            "status": "移入回收站"})
    for key, new in current.items():
        previous = old.get(key)
        if previous and previous.updated_at == new.updated_at:
            # Derived boundaries affect the preview but aren't database writes.
            if new.follows_release:
                before = previous.finish(old_next.get(key))
                after = new.finish(new_next.get(key))
                if before != after:
                    notices.append(f"{new.title} · 结束联动：{format_date(*before)} → {format_date(*after)}")
            continue
        status = "新增" if not previous else "调整"
        if action == "restore" and not previous:
            status = "还原"
        if previous and new.cancelled != previous.cancelled:
            status = "取消" if new.cancelled else "恢复"
        extra = []
        if previous:
            if action == "generate" and data["overwrite"]:
                status = "覆盖时间"
                extra.extend(template_diff(previous, new))
            old_tags = "、".join(t.name for t in previous.tags.all())
            new_tags = "、".join(t.name for t in new.tags.all())
            if old_tags != new_tags:
                extra.append(f"标签 {old_tags or '无'} → {new_tags or '无'}")
            if previous.link != new.link:
                extra.append(f"公告链接 {previous.link or '无'} → {new.link or '无'}")
        changes.append({"event": new, "old": dates(previous, old_next.get(key)) if previous else "",
                        "new": dates(new, new_next.get(key)), "status": status, "extra": extra,
                        "clears_end": bool(action == "generate" and previous and previous.end_day
                                           and new.end_mode == End.MANUAL and not new.end_day)})
    return changes, notices


ACTIONS = {"versions": "安排版本", "extend": "续排下一版", "generate": "补关联事件", "new": "新建事件",
           "copy": "复制事件", "bulk": "批量编辑", "merge": "合并标签",
           "edit": "编辑事件", "cancel": "取消或恢复事件", "trash": "删除事件", "restore": "还原事件"}


@staff
@transaction.atomic
def work(request, action, pk=None):
    if action not in ACTIONS or (pk is None and action not in ("new", "versions", "generate", "bulk", "merge")):
        raise Http404
    recycle = action in ("trash", "restore")
    source = removed_roots() if action == "restore" else Event.objects.all()
    event = get_object_or_404(source, pk=pk) if pk else None
    ctx = context(request, event)
    game = ctx["game"]
    if not game and not recycle and action not in ("new", "edit", "cancel", "copy", "bulk", "merge"):
        raise Http404
    posted = request.POST if request.method == "POST" else None
    if action == "copy":
        if event.version:
            raise Http404
        form = EventForm(posted, initial=copy_initial(event))
    elif action == "bulk":
        try:
            revisions = json.loads((posted or {}).get("selection", "null"))
            if (not isinstance(revisions, dict) or not revisions or
                    any(not k.isascii() or not k.isdecimal() or len(k) > 18 for k in revisions)):
                raise ValueError
        except ValueError:
            raise Http404
        rows = list(Event.objects.filter(game=game, cancelled=False, pk__in=revisions)
                    .order_by("day", "pk").prefetch_related("tags"))
        if len(rows) != len(revisions) or any(revisions.get(str(e.pk)) != e.updated_at.isoformat() for e in rows):
            messages.error(request, "所选日程已变化或不可编辑，请重新选择。")
            return redirect(reverse("board") + f"?game={ctx['scope']}")
        ctx["selected"] = rows
        if "open" in posted:
            posted = None
        form = BulkForm(posted, initial={"selection": revisions})
    elif action == "merge":
        form = MergeForm(posted)
    elif action == "versions":
        form = ReleasesForm(game, posted)
        if request.GET.get("single") == "1":
            form.initial["count"] = 0
        ctx["anchors"] = {str(e.pk): [e.version, str(e.day)] for e in form.fields["anchor"].queryset}
        ctx["rows"] = {k: v for k, v in (posted or {}).items() if k.startswith(("label_", "date_"))}
    elif action == "extend":
        if not event.version:
            raise Http404
        form = ExtendForm(event, posted)
        if posted is not None:
            posted = form.data
    elif action == "generate":
        form = GenerateForm(game, posted)
    elif recycle:
        # The first page is already a preview. Only a signed POST can commit it.
        if request.method == "GET":
            posted = QueryDict()
        form = forms.Form(posted)
        ctx["recycle"] = True
    elif action == "cancel":
        form = forms.Form(posted)
    else:
        form = EventForm(posted, event=event)
        if not game and not event:
            form.initial["kind"] = Kind.objects.filter(code="other").first()
    ctx.update(form=form, action=action, heading=ACTIONS[action], event=event, tags=Tag.objects.all())
    if not game and action == "new":
        ctx["heading"] = "新增通用事件"
    if posted is not None and form.is_valid():
        # Bind the confirmation to the original input AND current database state.
        payload = {k: posted.getlist(k) for k in sorted(posted) if k not in ("csrfmiddlewaretoken", "confirm")}
        baseline = [fingerprint(game), event.removal_id if recycle else None]
        if action == "bulk":
            form.cleaned_data["rows"] = rows
        scope_events = None if action == "merge" else Event.all_objects.filter(game=game).order_by("pk").prefetch_related("tags")
        original = history.capture(scope_events) if "confirm" in posted or action == "merge" else None
        merged = {}
        if action == "merge":
            baseline.append(original)
            tag = form.cleaned_data["source_tag"]
            merged[str(tag.pk)] = tag.name
        try:
            with transaction.atomic():
                changes, notices = changeset(action, game, event, form.cleaned_data)
                outcome = [(c["status"], c["event"].title, c["old"], c["new"], c.get("extra")) for c in changes]
                digest = hashlib.sha256(json.dumps(
                    [ctx["scope"], action, pk, baseline, payload, outcome, notices], sort_keys=True
                ).encode()).hexdigest()
                if "confirm" in posted:
                    if signing.loads(posted["confirm"], salt="plan", max_age=900) != digest:
                        raise ValidationError("数据或输入已变化，请重新预览。")
                    label = ACTIONS[action]
                    if action == "generate" and any(c["status"] == "覆盖时间" for c in changes):
                        label = "补关联事件并覆盖时间"
                    history.record(label, original, merged=merged,
                                   events=scope_events.all() if scope_events is not None else None)
                    if recycle:
                        messages.success(request, "已移入回收站。" if action == "trash" else "已还原事件。")
                    else:
                        messages.success(request, f"已保存 {len(changes)} 条日程。")
                    target = reverse("board") + f"?game={ctx['scope']}"
                    if not game and changes and action not in ("trash", "merge"):
                        target += f"&ref={changes[0]['event'].pk}"
                    if action == "extend":
                        target += f"#entry-{schedule.next_release(event).pk}"
                    return redirect(target)
                if recycle:
                    affected = sum(c["status"] in ("移入回收站", "还原") for c in changes)
                    ctx.update(affected=affected, adjusted=len(changes) - affected)
                if action == "generate":
                    added = sum(c["status"] == "新增" for c in changes)
                    total = len(form.cleaned_data["selected"]) * len(form.cleaned_data["rules"])
                    ctx.update(added=added, overwritten=len(changes) - added, skipped=total - len(changes))
                ctx.update(changes=changes, notices=notices, preview=True,
                           token=signing.dumps(digest, salt="plan"))
                transaction.set_rollback(True)
        except signing.BadSignature:
            form.add_error(None, "预览已过期，请重新预览。")
        except ValidationError as exc:
            form.add_error(None, exc)
        if pk:
            ctx["event"] = source.get(pk=pk)
    return render(request, "planner/work.html", ctx)
