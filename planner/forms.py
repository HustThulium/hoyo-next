import re

from django import forms
from django.http import QueryDict
from django.utils import timezone

from .models import End, Event, Kind, Rule, Tag
from .schedule import next_release, plus


def date_field(label, required=True):
    return forms.DateField(label=label, required=required, widget=forms.DateInput(
        format="%Y-%m-%d", attrs={"type": "date"}))


def clock_field(label):
    return forms.TimeField(label=label, required=False, widget=forms.TimeInput(
        format="%H:%M", attrs={"type": "time"}))


class ReleasesForm(forms.Form):
    anchor = forms.ModelChoiceField(label="从已有版本继续", required=False,
                                   queryset=Event.objects.none(), empty_label="新建起始版本")
    version = forms.CharField(label="起始版本号", max_length=24, initial="1.0", required=False)
    day = date_field("起始更新日", required=False)
    clock = clock_field("更新时刻")
    count = forms.IntegerField(label="向后生成（个）", min_value=0, max_value=24, initial=5)
    weeks = forms.IntegerField(label="默认周期（周）", min_value=1, max_value=52, initial=6)

    def __init__(self, game, *args, **kwargs):
        super().__init__(*args, **kwargs)
        versions = Event.objects.filter(game=game).exclude(version="")
        self.fields["anchor"].queryset = versions.exclude(
            pk__in=versions.filter(source__isnull=False).values("source_id")).order_by("-day")
        self.fields["day"].initial = timezone.localdate

    def clean(self):
        data = super().clean()
        if self.errors:
            return data
        anchor = data.get("anchor")
        if anchor and not data["count"]:
            raise forms.ValidationError("从末版续排时请至少增加一个版本。")
        if not anchor and (not data.get("day") or not data.get("version")):
            raise forms.ValidationError("请填写起始版本号和更新日。")
        rows = [] if anchor else [(data["version"], data["day"])]
        try:
            for i in range(1, data["count"] + 1):
                rows.append((self.data.get(f"label_{i}", "").strip(),
                             self.fields["day"].clean(self.data.get(f"date_{i}"))))
        except forms.ValidationError:
            raise forms.ValidationError("请检查预排日期。")
        if not all(v and d for v, d in rows):
            raise forms.ValidationError("请在预排表中填完全部版本号和日期。")
        data["rows"] = rows
        return data


def increment_version(version):
    def increment(match):
        digits = match.group()
        return str(int(digits) + 1).zfill(len(digits))

    result = re.sub(r"\d+$", increment, version)
    return result if result != version else ""


class ExtendForm(forms.Form):
    version = forms.CharField(label="新版本号", max_length=24)
    day = date_field("更新日期")
    clock = clock_field("更新时刻")
    linked = forms.ModelMultipleChoiceField(
        label="沿用的关联事件", queryset=Event.objects.none(), required=False,
        widget=forms.CheckboxSelectMultiple,
    )

    def __init__(self, anchor, data=None):
        self.anchor = anchor
        linked = anchor.children.filter(
            game=anchor.game, rule__isnull=False, cancelled=False, version=""
        ).select_related("rule", "kind").order_by("offset", "pk")
        defaults = {
            "version": increment_version(anchor.version),
            "day": plus(anchor.day, anchor.offset or 42).isoformat(),
            "clock": anchor.clock.strftime("%H:%M") if anchor.clock else "",
            "linked": [str(e.pk) for e in linked],
        }
        if data is not None and "suggest" in data and "confirm" not in data:
            # The shortcut immediately previews the same values the form will submit.
            data = QueryDict(mutable=True)
            data.update({k: defaults[k] for k in ("version", "day", "clock")})
            if defaults["linked"]:
                data.setlist("linked", defaults["linked"])
        super().__init__(data, initial=defaults)
        self.fields["linked"].queryset = linked
        self.fields["linked"].label_from_instance = lambda e: f"{e.rule.name}　{e.offset:+d} 天"

    def clean(self):
        data = super().clean()
        if self.anchor.cancelled or not self.anchor.version or next_release(self.anchor):
            raise forms.ValidationError("该版本已取消或已续排，请返回列表从末版继续。")
        return data


class GenerateForm(forms.Form):
    selected = forms.ModelMultipleChoiceField(label="选择版本", queryset=Event.objects.none(),
                                              widget=forms.CheckboxSelectMultiple)
    rules = forms.ModelMultipleChoiceField(label="选择模板项", queryset=Rule.objects.none(),
                                           widget=forms.CheckboxSelectMultiple)
    overwrite = forms.BooleanField(label="按最新模板覆盖已有事件的时间", required=False)

    def __init__(self, game, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["selected"].queryset = Event.objects.filter(game=game, cancelled=False).exclude(
            version="").order_by("day")
        self.fields["selected"].label_from_instance = lambda e: f"{e.version}　{e.day}"
        self.fields["rules"].queryset = Rule.objects.filter(game=game).order_by("offset", "id")
        self.fields["rules"].label_from_instance = lambda r: (
            f"{r.name}　{r.offset:+d} 天" + (r.clock.strftime(" %H:%M") if r.clock else "")
        )


def split(text):
    return list(dict.fromkeys(s.strip() for s in re.split(r"[,，、;；\n]+", text) if s.strip()))


def copy_initial(event):
    initial = {key: getattr(event, key) for key in ("kind", "day", "clock", "note")}
    initial.update(title=event.title[:115] + "（副本）", tags="，".join(t.name for t in event.tags.all()),
                   characters="，".join(event.characters), end_mode=End.MANUAL)
    if event.end_day:
        initial.update(end_mode=End.START, end_offset=(event.end_day - event.day).days,
                       end_clock=event.end_clock)
    return initial


class BulkForm(forms.Form):
    selection = forms.JSONField(widget=forms.HiddenInput)
    shift = forms.IntegerField(label="日期平移（天）", min_value=-365, max_value=365,
                               required=False, initial=0)
    clock = clock_field("统一开始时刻")
    add = forms.CharField(label="添加标签", max_length=300, required=False,
                          widget=forms.TextInput(attrs={"list": "tag-list"}))
    remove = forms.CharField(label="移除标签", max_length=300, required=False,
                             widget=forms.TextInput(attrs={"list": "tag-list"}))
    link = forms.URLField(label="统一公告链接", required=False, assume_scheme="https", max_length=200)

    def clean(self):
        d = super().clean()
        for field in ("add", "remove"):
            d[field] = split(d.get(field, ""))
            if any(len(name) > 40 for name in d[field]):
                self.add_error(field, "每个标签最多 40 字。")
        if self.errors:
            return d
        if set(d["add"]) & set(d["remove"]):
            raise forms.ValidationError("不能同时添加和移除同一标签。")
        if not any(d.get(k) for k in ("shift", "clock", "add", "remove", "link")):
            raise forms.ValidationError("请至少设置一项修改。")
        return d


class MergeForm(forms.Form):
    source_tag = forms.ModelChoiceField(label="要合并的标签", queryset=Tag.objects.all())
    target_tag = forms.ModelChoiceField(label="保留的标签", queryset=Tag.objects.all())

    def clean(self):
        d = super().clean()
        if d.get("source_tag") and d["source_tag"] == d.get("target_tag"):
            raise forms.ValidationError("请选择两个不同的标签。")
        return d


class EventForm(forms.Form):
    title = forms.CharField(label="事件标题", max_length=120)
    kind = forms.ModelChoiceField(label="类型", queryset=Kind.objects.all(), empty_label=None)
    version = forms.CharField(label="版本号", max_length=24)
    duration = forms.IntegerField(label="本版持续天数", min_value=1, max_value=730)
    day = date_field("开始日期")
    clock = clock_field("开始时刻")
    locked = forms.BooleanField(label="锁定开始", required=False)
    official = forms.BooleanField(label="已确认", required=False)
    end_mode = forms.ChoiceField(label="结束依据", choices=End.choices)
    end_offset = forms.IntegerField(label="结束偏移（天）", min_value=-365, max_value=365,
                                    initial=0, required=False)
    end_day = date_field("结束日期", required=False)
    end_clock = clock_field("结束时刻")
    end_locked = forms.BooleanField(label="锁定结束", required=False)
    tags = forms.CharField(label="标签", required=False, max_length=300,
                           widget=forms.TextInput(attrs={"placeholder": "周年庆，充值活动", "list": "tag-list"}))
    characters = forms.CharField(label="角色名", required=False, max_length=500,
                                 widget=forms.TextInput(attrs={"placeholder": "多个名称用逗号分隔"}))
    note = forms.CharField(label="备注", required=False, max_length=2000, widget=forms.Textarea(attrs={"rows": 2}))
    link = forms.URLField(label="公告链接", required=False, assume_scheme="https", max_length=200)
    published = forms.BooleanField(label="标记为发布", required=False)
    count = forms.IntegerField(label="总次数（含首次）", min_value=1, max_value=52, initial=1)
    interval = forms.IntegerField(label="重复间隔（天）", min_value=1, max_value=365, initial=7)
    single = forms.BooleanField(label="只改本次，保留下一次日期", required=False)

    def __init__(self, *args, event=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.event = event
        self.fields["day"].initial = timezone.localdate
        if event:
            self.fields.pop("count")
            self.fields.pop("interval")
            self.initial.update({key: getattr(event, key) for key in self.fields
                                 if key not in ("tags", "characters", "duration", "single")})
            self.initial["tags"] = "，".join(event.tags.values_list("name", flat=True))
            self.initial["characters"] = "，".join(event.characters)
        if not event or not event.series:
            self.fields.pop("single")
        if not event or not event.rule_id:
            self.fields["end_mode"].choices = End.choices[:2]
        if event and event.version:
            self.fields["kind"].disabled = True
            self.fields["end_mode"].choices = [
                ("auto", "自动跟随下一版本"), (End.MANUAL, "手动指定"), End.choices[1]]
            if event.follows_release:
                self.initial["end_mode"] = "auto"
            following = next_release(event)
            self.following = following if following and not following.cancelled else None
            if following:
                self.initial["duration"] = following.offset
            else:
                self.fields.pop("duration")
        else:
            self.fields.pop("duration")
            self.fields.pop("version")
            self.fields["kind"].queryset = Kind.objects.exclude(code="update")

    def clean(self):
        d = super().clean()
        d["tags"] = split(d.get("tags", ""))
        d["characters"] = split(d.get("characters", ""))
        if any(len(t) > 40 for t in d["tags"]):
            self.add_error("tags", "每个标签最多 40 字。")
        d["end_offset"] = d.get("end_offset") or 0
        if self.event and self.event.version:
            if d.get("end_mode") == "auto":
                d.update(end_mode=End.MANUAL, end_day=None, end_clock=None, end_offset=0)
            if d.get("end_mode") == End.MANUAL and not d.get("end_day"):
                d.update(end_locked=False, end_clock=None)
        if d.get("end_mode") != End.MANUAL and not d.get("end_day"):
            d["end_locked"] = False
        return d
