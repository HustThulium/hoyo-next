"""One transaction per preview or commit. Dates are local calendar days, not UTC instants."""
from datetime import timedelta
from graphlib import CycleError, TopologicalSorter
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.utils import timezone

from .models import End, Event, Kind, Removal, Tag


def plus(day, days):
    try:
        return day + timedelta(days=days)
    except OverflowError:
        raise ValidationError("偏移量超出有效日期范围。")


def next_release(release):
    return release.children.exclude(version="").first()


def releases(game, anchor, rows, clock):
    previous = anchor
    update = Kind.objects.get(code="update")
    if anchor and (next_release(anchor) or not anchor.version or anchor.game_id != game.pk):
        raise ValidationError("请选择同一游戏尚无后续版本的版更。")
    for version, day in rows:
        if not version or len(version) > 24:
            raise ValidationError("请填写不超过 24 字的版本号。")
        if Event.objects.filter(game=game, version=version).exists():
            raise ValidationError(f"{version} 已存在，请从末版续排或修改版本号。")
        gap = (day - previous.day).days if previous else 0
        if previous and gap <= 0:
            raise ValidationError("后续版本日期必须晚于前一版。")
        previous = Event.objects.create(game=game, kind=update, version=version,
            title=f"{version} 版本更新", source=previous, day=day, clock=clock, offset=gap)
    return previous


def extend_release(anchor, data):
    """Copy relative scheduling rules, not release-specific content or status."""
    release = releases(anchor.game, anchor, [(data["version"], data["day"])], data["clock"])
    for item in data["linked"]:
        title = f"{release.version} {item.rule.name}"
        if Event.objects.filter(game=anchor.game, title=title).exists():
            raise ValidationError(f"{title} 与已有事件同名，请先核对。")
        Event.objects.create(
            game=anchor.game, kind=item.kind, title=title, source=release, rule=item.rule,
            offset=item.offset, day=plus(release.day, item.offset), clock=item.clock,
            end_mode=item.end_mode, end_offset=item.end_offset,
            end_clock=item.end_clock if item.end_mode != End.MANUAL else None,
        )


def elapsed(day, clock, now):
    return day is not None and (day < now.date() or
                                (day == now.date() and clock is not None and clock < now.time()))


def relative_end(event, release, following):
    anchor = {End.START: event, End.RELEASE: release, End.NEXT: following}[event.end_mode]
    return plus(anchor.day, event.end_offset) if anchor else None


def overwrite_times(event, rule, release, following, now):
    """Keep each protected boundary together with its original scheduling rule."""
    kept = []
    fields = ("day", "offset", "clock", "end_day", "end_mode", "end_offset", "end_clock")
    before = {field: getattr(event, field) for field in fields}
    if event.locked or elapsed(event.day, event.clock, now):
        kept.append("开始已锁定" if event.locked else "开始已发生")
    else:
        event.offset, event.clock = rule.offset, rule.clock
        event.day = plus(release.day, event.offset)
    if event.end_locked or elapsed(event.end_day, event.end_clock, now):
        kept.append("结束已锁定" if event.end_locked else "结束已发生")
    else:
        event.end_mode, event.end_offset, event.end_clock = rule.end_mode, rule.end_offset, rule.end_clock
        event.end_day = None if event.end_mode == End.MANUAL else relative_end(event, release, following)
    changed = [field for field in fields if before[field] != getattr(event, field)]
    if changed:
        event.save(update_fields=[*changed, "updated_at"])
    if kept:
        return f"{event.title} · {'、'.join(kept)}，保留原设置"
    if not changed:
        return f"{event.title} · 时间设置已一致，跳过"


def generate(selected, rules, *, overwrite=False):
    notices = []
    now = timezone.localtime()
    selected, rules = list(selected), list(rules)
    children = Event.objects.filter(source__in=selected)
    existing = {(e.source_id, e.rule_id): e for e in children if e.rule_id}
    following = {e.source_id: e for e in children if e.version}
    titles = set(Event.objects.filter(game_id__in={e.game_id for e in selected}).values_list("game_id", "title"))
    for release in selected:
        for rule in rules:
            if release.game_id != rule.game_id or not release.version:
                raise ValidationError("请选择同一游戏的版本与模板。")
            title = f"{release.version} {rule.name}"
            key = release.pk, rule.pk
            event = existing.get(key)
            if event:
                if event.cancelled or not overwrite:
                    reason = "已取消" if event.cancelled else "已存在"
                    notices.append(f"{event.title} · {reason}，跳过")
                else:
                    notice = overwrite_times(event, rule, release, following.get(release.pk), now)
                    if notice:
                        notices.append(notice)
                continue
            if (release.game_id, title) in titles:
                raise ValidationError(f"{title} 与已有事件同名，请先核对。")
            titles.add((release.game_id, title))
            existing[key] = Event.objects.create(game_id=release.game_id, kind_id=rule.kind_id, title=title,
                rule=rule, source=release, day=plus(release.day, rule.offset),
                offset=rule.offset, clock=rule.clock, end_mode=rule.end_mode,
                end_offset=rule.end_offset, end_clock=rule.end_clock)
    return notices


def set_tags(event, names):
    event.tags.set([Tag.objects.get_or_create(name=name)[0] for name in names])


def apply_announcement_lock(event, was_official):
    # Re-saving an announced event must respect any subsequent manual unlock.
    if event.official and not was_official:
        event.locked = True
        event.end_locked = bool(event.end_day)


def create_events(game, data):
    previous = None
    count, interval = data["count"], data["interval"]
    series = uuid4() if count > 1 else None
    for pos in range(count):
        shift = pos * interval
        event = Event(game=game, source=previous, series=series, position=pos,
                      offset=interval if pos else 0, **fields(data))
        event.day = plus(event.day, shift)
        if event.end_day:
            event.end_day = plus(event.end_day, shift)
        if event.official and event.end_mode == End.START:
            event.end_day = plus(event.day, event.end_offset)
        apply_announcement_lock(event, False)
        event.save()
        set_tags(event, data["tags"])
        previous = event


def fields(data):
    return {key: data[key] for key in (
        "kind", "title", "day", "clock", "official", "locked", "end_mode", "end_day",
        "end_clock", "end_offset", "end_locked", "characters", "note", "link", "published",
    )}


def edit(event, data):
    before, was_official = event.day, event.official
    locked, end_locked = event.locked, event.end_locked
    old_version = event.version
    for key, val in fields(data).items():
        setattr(event, key, val)
    apply_announcement_lock(event, was_official)
    if event.version:
        event.version = data["version"]
        if old_version != event.version:
            if Event.objects.exclude(pk=event.pk).filter(game=event.game, version=event.version).exists():
                raise ValidationError("该版本号已存在。")
            prefix = old_version + " "
            for child in event.children.filter(rule__isnull=False, title__startswith=prefix):
                child.title = event.version + " " + child.title[len(prefix):]
                child.save()
            if event.title == prefix + "版本更新":
                event.title = event.version + " 版本更新"
        successor = next_release(event)
        if successor and successor.offset != data["duration"]:
            successor.offset = data["duration"]
            successor.save()
    if event.source_id and event.day != before and not (locked and not event.locked):
        event.offset = (event.day - event.source.day).days
    if data.get("single") and event.series:
        for child in event.children.all():
            child.offset = (child.day - event.day).days
            child.save()
    event.save()
    set_tags(event, data["tags"])
    return {
        (event.pk, part) for part, changed in [
            ("start", locked and not event.locked), ("end", end_locked and not event.end_locked)
        ] if changed
    }


def move_to_bin(event):
    successor = event.children.filter(rule__isnull=True).first()
    removal = Removal.objects.create(
        root_id=event.pk, successor_id=successor.pk if successor else None,
        successor_offset=successor.offset if successor else None,
    )
    # Only template children belong to a release. Never follow the entire release chain.
    members = [event, *event.children.filter(rule__isnull=False)]
    for member in members:
        member.removal = removal
        member.save(update_fields=["removal", "updated_at"])
    if successor:
        successor.source_id = event.source_id
        successor.offset = (successor.day - event.source.day).days if event.source_id else 0
        successor.save(update_fields=["source", "offset", "updated_at"])


def restore_from_bin(event):
    removal = event.removal
    active = Event.objects.filter(game_id=event.game_id)
    if event.source_id and not active.filter(pk=event.source_id).exists():
        raise ValidationError("上游事件已删除，请先还原上游事件。")
    if event.version and active.filter(version=event.version).exists():
        raise ValidationError("该版本号已重新使用，请先处理同名版本。")
    if event.rule_id and active.filter(source_id=event.source_id, rule_id=event.rule_id).exists():
        raise ValidationError("本版已重新生成同一模板事件，无法覆盖。")
    successor = None
    if removal.successor_id:
        successor = active.filter(pk=removal.successor_id, source_id=event.source_id).first()
        if not successor:
            raise ValidationError("后续排期已变化，请先还原后续事件或核对关联关系。")
    if event.version and event.source_id:
        if active.filter(source_id=event.source_id).exclude(version="").exclude(pk=removal.successor_id).exists():
            raise ValidationError("上游版本已有新的后续版本，请先核对排期。")
    if successor:
        # Free the predecessor's unique successor slot before restoring the removed release.
        successor.source = event
        successor.offset = removal.successor_offset
        successor.save(update_fields=["source", "offset", "updated_at"])
    for member in Event.all_objects.filter(removal=removal):
        member.removal = None
        member.save(update_fields=["removal", "updated_at"])


def bulk_edit(rows, data):
    now = timezone.localtime()
    days = data["shift"] or 0
    for item in rows:
        clock = data["clock"] or item.clock
        changed = days or clock != item.clock
        if changed:
            past = item.day < now.date() or (item.day == now.date() and item.clock and item.clock <= now.time())
            if item.locked or past or (days and item.end_day and item.end_locked):
                raise ValidationError(f"「{item.title}」已锁定或已发生，请单独编辑或取消勾选。")
            item.day = plus(item.day, days)
            item.clock = clock
            if days and item.end_day and item.end_mode == End.MANUAL:
                item.end_day = plus(item.end_day, days)
        if data["link"] and item.link != data["link"]:
            item.link = data["link"]
            changed = True
        names = [tag.name for tag in item.tags.all()]
        new = list(dict.fromkeys([n for n in names if n not in data["remove"]] + data["add"]))
        if new != names:
            if len("，".join(new)) > 300:
                raise ValidationError(f"「{item.title}」的标签总长将超过 300 字。")
            set_tags(item, new)
            changed = True
        if changed:
            item.save()


def recalculate(game, original, unlocked=(), changed_successor_of=None, shifted=()):
    """Starts form a DAG. Ends depend only on starts and run in a second pass."""
    items = {e.pk: e for e in Event.objects.filter(game=game)}
    if any(e.source_id and e.source_id not in items for e in items.values()):
        raise ValidationError("禁止跨游戏引用。")
    graph = {e.pk: [e.source_id] if e.source_id else [] for e in items.values()}
    try:
        order = list(TopologicalSorter(graph).static_order())
    except CycleError:
        raise ValidationError("排期存在循环依赖。")
    successors = {e.source_id: e for e in items.values() if e.version and e.source_id}
    now = timezone.localtime()
    notices = []
    changed = {k for k,e in items.items() if k not in original or e.updated_at != original[k].updated_at}
    # Direct edits are already stored. Only write again if propagation changed a field.
    dirty = set()

    def update(e, part, target):
        start = part == "start"
        field = "day" if start else "end_day"
        current = getattr(e, field)
        if current == target:
            return
        old = original.get(e.pk)
        old_date = getattr(old, field, None)
        clock = (old.clock if start else old.end_clock) if old else None
        past = elapsed(old_date, clock, now)
        locked = e.locked if start else e.end_locked
        if locked or (past and (e.pk, part) not in unlocked):
            reason = "已锁定" if locked else "已发生"
            label = "开始" if start else "结束"
            notices.append(f"{e.title} · {label}{reason}，保留 {current or '待定'}，推算为 {target or '待定'}")
        else:
            setattr(e, field, target)
            changed.add(e.pk)
            dirty.add(e.pk)

    for key in order:
        e = items[key]
        if not e.source_id:
            continue
        if key not in changed and e.source_id not in changed:
            continue
        source = items[e.source_id]
        # The parent has already moved in topological order. Selected descendants
        # use their requested absolute day, so a group shift is applied only once.
        if key in shifted:
            e.offset = (e.day - source.day).days
            dirty.add(key)
        if (e.version or e.series) and e.offset <= 0:
            raise ValidationError("版本或重复事件必须晚于前一项。")
        update(e, "start", plus(source.day, e.offset))
        if (e.version or e.series) and e.day <= source.day:
            raise ValidationError(f"{e.title} 与前一项顺序冲突，请先核对锁定日期。")

    for e in items.values():
        following = successors.get(e.source_id)
        check_end = e.end_mode == End.NEXT and e.source_id == changed_successor_of
        if e.pk not in changed and e.source_id not in changed and not (
                check_end or (e.end_mode == End.NEXT and following and following.pk in changed)):
            continue
        if e.end_mode != End.MANUAL:
            target = relative_end(e, items.get(e.source_id), following)
            if target is None:
                notices.append(f"{e.title} 缺少下一版日期，结束待定")
            update(e, "end", target)
        e.clean()
        if e.pk in dirty:
            e.save()
    return notices
