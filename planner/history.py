"""Reversible, transactional changes made through the scheduling workbench."""
from uuid import UUID

from django.core.exceptions import ValidationError

from .models import ChangeBatch, Event, Removal, Tag


def capture(events=None):
    # Keep only changed rows in the journal. Include archived events for deletion
    # and tag merges. Do not restore timestamps, which are optimistic edit tokens.
    if events is None:
        events = Event.all_objects.order_by("pk").prefetch_related("tags")
    rows = {}
    for obj in events:
        row = {}
        for field in Event._meta.concrete_fields:
            key = field.attname
            if key == "updated_at":
                continue
            value = getattr(obj, key)
            if hasattr(value, "isoformat"):
                value = value.isoformat()
            elif isinstance(value, UUID):
                value = str(value)
            row[key] = value
        row["tags"] = [[tag.pk, tag.name] for tag in obj.tags.all()]
        rows[str(obj.pk)] = row
    return rows


LINK_FIELDS = ("day", "source_id", "offset", "removal_id", "version", "rule_id", "end_mode", "end_offset")


def neighbors(before, after, current):
    # A new child, a replaced next version or a changed anchor can make an
    # otherwise exact rollback unsafe. Ignore unrelated events and metadata.
    anchors = set()
    for key, row in after.items():
        old = before.get(key, {})
        if not old or any(old[k] != row[k] for k in LINK_FIELDS):
            anchors.update((row["id"], row["source_id"], old.get("source_id")))
    anchors.discard(None)
    return {key: [row[k] for k in LINK_FIELDS] for key, row in current.items()
            if key not in after and not row["removal_id"]
            and (row["id"] in anchors or row["source_id"] in anchors)}


def record(label, original, *, merged=None, undo_of=None, events=None):
    current = capture(events)
    after = {key: row for key, row in current.items() if original.get(key) != row}
    if not after:
        return None
    before = {key: original[key] for key in after if key in original}
    return ChangeBatch.objects.create(
        label=label, before=before, after=after, merged=merged or {}, undo_of=undo_of,
        dependencies=neighbors(before, after, current),
    )


def check_undo(batch, current):
    if batch.undo_of_id or ChangeBatch.objects.filter(undo_of=batch).exists():
        raise ValidationError("该批次已撤销或属于撤销记录。")
    for key, row in batch.after.items():
        if current.get(key) != row:
            raise ValidationError(f"「{row['title']}」已有后续修改。请先处理较新的批次。")
    if neighbors(batch.before, batch.after, current) != batch.dependencies:
        raise ValidationError("关联排期已有变化，请先处理较新的关联批次。")
    tags = dict(Tag.objects.values_list("pk", "name"))
    for key, name in batch.merged.items():
        if int(key) in tags or name in tags.values():
            raise ValidationError(f"原标签「{name}」已被重新使用。")
        tags[int(key)] = name
    for row in batch.before.values():
        if any(tags.get(pk) != name for pk, name in row["tags"]):
            raise ValidationError("原标签已改名或删除，无法安全撤销。")


def undo(batch, current):
    check_undo(batch, current)
    for key, name in batch.merged.items():
        Tag.objects.create(pk=int(key), name=name)

    # Undo creation by archiving it. Keep newly created template children
    # together with their newly created parent, never with a pre-existing one.
    created = batch.after.keys() - batch.before.keys()
    groups = {}
    for key in created:
        row = batch.after[key]
        parent = str(row["source_id"])
        root = parent if row["rule_id"] and parent in created else key
        groups.setdefault(root, []).append(key)
    for root, keys in groups.items():
        removal = Removal.objects.create(root_id=int(root))
        for event in Event.objects.filter(pk__in=keys):
            event.removal = removal
            event.save(update_fields=["removal", "updated_at"])

    # Release occupied unique slots before relinking successors, then restore
    # previously archived rows. Any conflict rolls back the whole transaction.
    def priority(row):
        if row["removal_id"]:
            return 0
        return 2 if batch.after[str(row["id"])]["removal_id"] else 1

    for row in sorted(batch.before.values(), key=priority):
        event = Event.all_objects.get(pk=row["id"])
        for field in Event._meta.concrete_fields:
            key = field.attname
            if key in row:
                setattr(event, key, field.to_python(row[key]))
        event.clean()
        event.save()
        event.tags.set([pk for pk, _ in row["tags"]])


LABELS = {
    "title": "标题", "day": "开始日期", "clock": "开始时刻", "end_day": "截止日期",
    "end_clock": "截止时刻", "version": "版本", "locked": "开始锁定", "end_locked": "结束锁定",
    "official": "已确认", "published": "已发布", "cancelled": "取消", "tags": "标签",
    "characters": "角色", "note": "备注", "link": "链接", "kind_id": "类型编号",
    "source_id": "上游编号", "offset": "开始偏移", "end_offset": "截止偏移",
    "end_mode": "截止依据", "removal_id": "回收站",
}


def display(key, value):
    if key == "end_mode":
        return dict(Event._meta.get_field("end_mode").choices).get(value, value)
    if key == "tags":
        return "、".join(name for _, name in value) or "无"
    if key == "characters":
        return "、".join(value) or "无"
    if key == "removal_id" or isinstance(value, bool):
        return "是" if value else "否"
    return str(value) if value is not None and value != "" else "无"


def details(batch):
    for key, row in batch.after.items():
        previous = batch.before.get(key)
        if previous:
            fields = [(label, display(k, previous[k]), display(k, row[k]))
                      for k, label in LABELS.items() if previous[k] != row[k]]
        else:
            fields = [("新增", "无", row["day"] + " " + (row["clock"] or ""))]
        yield {"title": row["title"], "fields": fields, "created": not previous}
