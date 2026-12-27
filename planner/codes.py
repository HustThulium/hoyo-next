"""Staff tools for redeem codes, independent of the event schedule."""
from datetime import date, datetime, time, timedelta
from uuid import uuid4

from django import forms
from django.contrib import messages
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Case, F, Q, Value, When
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST, require_http_methods

from .forms import clock_field, date_field
from .models import Game, RedeemCode
from .views import staff

Status = RedeemCode.Status
PHASES = {"active": "可用", "pending": "待生效", "expired": "已过期",
          Status.DRAFT: "草稿", Status.WITHDRAWN: "已下架"}

# Beijing broadcast time, calendar days to expiry, exclusive cutoff. Suggestions only.
PREVIEW_TIMES = {
    "原神": ("20:00", 3, "12:00"),
    "崩坏：星穹铁道": ("19:30", 3, "00:00"),
    "绝区零": ("19:30", 2, "23:59:59"),
}


def preview_times(game, day):
    start, days, end = PREVIEW_TIMES[game]
    return {"start_day": day.isoformat(), "start_clock": start,
            "end_day": (day + timedelta(days=days)).isoformat(), "end_clock": end}


def new_code_times(data, initial):
    today = timezone.localdate()
    games = {str(pk): name for pk, name in Game.objects.filter(name__in=PREVIEW_TIMES).values_list("pk", "name")}
    presets = {key: preview_times(name, today) for key, name in games.items()}
    if data is None:
        initial.update(presets.get(initial["game"], {}))
    elif data.get("preset_day") and data.get("game") in games:
        # A form may be left open overnight. Only advance an untouched preset.
        game = data["game"]
        try:
            previous = date.fromisoformat(data["preset_day"])
            old = preview_times(games[game], previous)
        except (ValueError, OverflowError):
            return presets, data
        if previous != today and all(data.get(k) == v for k, v in old.items()):
            data = data.copy()
            data["preset_day"] = today.isoformat()
            for field, value in presets[game].items():
                data[field] = value
    return presets, data


class CodeSettings(forms.Form):
    game = forms.ModelChoiceField(label="游戏", queryset=Game.objects.all(), empty_label="请选择游戏")
    status = forms.ChoiceField(label="发布状态", choices=Status.choices, initial=Status.DRAFT)
    start_day = date_field("生效日期", required=False)
    start_clock = clock_field("生效时刻")
    end_day = date_field("失效日期", required=False)
    end_clock = forms.TimeField(label="失效时刻", required=False, widget=forms.TimeInput(
        format="%H:%M:%S", attrs={"type": "time", "step": 1}))
    restrictions = forms.CharField(label="使用限制", max_length=200, required=False)
    source = forms.CharField(label="来源（仅后台可见）", max_length=500, required=False)

    def clean(self):
        data = super().clean()
        if self.errors:
            return data
        tz = timezone.get_default_timezone()
        start, end = data.pop("start_day"), data.pop("end_day")
        first, last = data.pop("start_clock"), data.pop("end_clock")
        if first and not start:
            self.add_error("start_day", "请同时填写生效日期。")
        if last and not end:
            self.add_error("end_day", "请同时填写失效日期。")
        if any(d and not 2 <= d.year <= 9998 for d in (start, end)):
            raise forms.ValidationError("日期超出支持范围。")
        if first and (first.second or first.microsecond):
            self.add_error("start_clock", "生效时刻请填写到分钟。")
        if last and last.microsecond:
            self.add_error("end_clock", "失效时刻请填写到秒。")
        data["date_only"] = bool(end and last is None)
        if data["date_only"]:
            end += timedelta(days=1)
        data["starts_at"] = datetime.combine(start, first or time.min, tz) if start else None
        data["expires_at"] = datetime.combine(end, last or time.min, tz) if end else None
        if start and end and data["starts_at"] >= data["expires_at"]:
            raise forms.ValidationError("失效时间必须晚于生效时间。")
        return data


class CodeRow(forms.Form):
    code = forms.CharField(label="兑换码", max_length=100, widget=forms.TextInput(
        attrs={"spellcheck": "false", "autocapitalize": "off", "autocomplete": "off"}))
    reward = forms.CharField(label="兑换内容", max_length=300, required=False)

    def clean_code(self):
        value = self.cleaned_data["code"]
        if any(c.isspace() for c in value):
            raise forms.ValidationError("兑换码中间不能包含空格或换行。")
        return value


@staff
def listing(request):
    now = timezone.now()
    codes = RedeemCode.objects.select_related("game").annotate(phase=Case(
        When(~Q(status=Status.PUBLISHED), then=F("status")),
        When(expires_at__lte=now, then=Value("expired")),
        When(starts_at__gt=now, then=Value("pending")),
        default=Value("active"),
    )).order_by("-created_at", "-pk")
    games = list(Game.objects.all())
    game = next((g for g in games if str(g.pk) == request.GET.get("game")), None)
    phase = request.GET.get("phase", "")
    if game:
        codes = codes.filter(game=game)
    if phase in PHASES:
        codes = codes.filter(phase=phase)
    page = Paginator(codes, 30).get_page(request.GET.get("page"))
    for code in page:
        code.label = PHASES[code.phase]
    return render(request, "planner/codes.html", {
        "heading": "兑换码管理", "games": games, "game": game,
        "phases": PHASES, "phase": phase, "page": page, "now": now,
    })


def check_duplicates(rows, game, instance):
    existing = RedeemCode.objects.filter(game=game, code__in=[
        row.cleaned_data["code"] for row in rows if row.cleaned_data
    ])
    if instance:
        existing = existing.exclude(pk=instance.pk)
    seen = set(existing.values_list("code", flat=True))
    for row in rows:
        if row.cleaned_data:
            value = row.cleaned_data["code"]
            if value in seen:
                row.add_error("code", "该游戏下已有相同兑换码，请检查本批次或已有记录。")
            seen.add(value)


@staff
@require_http_methods(["GET", "POST"])
@transaction.atomic
def edit(request, pk=None):
    instance = get_object_or_404(RedeemCode, pk=pk) if pk is not None else None
    initial = {"game": request.GET.get("game")}
    if instance:
        start = timezone.localtime(instance.starts_at) if instance.starts_at else None
        end = timezone.localtime(instance.expires_at) if instance.expires_at else None
        initial = {
            "game": instance.game_id, "status": instance.status,
            "start_day": start.date() if start else None, "start_clock": start.time() if start else None,
            "end_day": instance.expiry_day, "end_clock": end.time() if end and not instance.date_only else None,
            "restrictions": instance.restrictions, "source": instance.source,
        }
    data = request.POST if request.method == "POST" else None
    presets = {}
    if not instance:
        presets, data = new_code_times(data, initial)
    form = CodeSettings(data, initial=initial)
    limit = 1 if instance else 100
    row_set = forms.formset_factory(CodeRow, extra=0 if instance else 2, min_num=1, validate_min=True,
                                    max_num=limit, absolute_max=limit, validate_max=True)
    rows = row_set(data, prefix="codes", initial=[
        {"code": instance.code, "reward": instance.reward}
    ] if instance else [])
    if data is not None and form.is_valid() and rows.is_valid():
        shared = form.cleaned_data
        check_duplicates(rows, shared["game"], instance)
        if instance and data.get("revision") != instance.updated_at.isoformat():
            form.add_error(None, "该兑换码已被修改，请重新打开编辑页。")
        if form.is_valid() and rows.is_valid():
            if instance:
                values = rows[0].cleaned_data
                if instance.code != values["code"] or instance.game_id != shared["game"].pk:
                    instance.copy_key = uuid4()
                for field, value in (shared | values).items():
                    setattr(instance, field, value)
                instance.save()
                messages.success(request, "已保存兑换码。")
            else:
                batch = [RedeemCode(**shared, **row.cleaned_data) for row in rows if row.cleaned_data]
                RedeemCode.objects.bulk_create(batch)
                messages.success(request, f"已新增 {len(batch)} 条兑换码。")
            return redirect(reverse("codes", query=request.GET))
    return render(request, "planner/code_form.html", {
        "heading": "编辑兑换码" if instance else "新增兑换码", "instance": instance,
        "form": form, "rows": rows, "presets": presets,
        "limit": limit, "revision": request.POST.get("revision", "") if form.is_bound else (
            instance.updated_at.isoformat() if instance else ""),
    })


@staff
@require_POST
@transaction.atomic
def change_status(request, pk):
    code = get_object_or_404(RedeemCode, pk=pk)
    if request.POST.get("revision") != code.updated_at.isoformat():
        messages.error(request, "记录已变化，请核对后重试。")
    elif code.status != Status.PUBLISHED and code.expires_at and code.expires_at <= timezone.now():
        messages.error(request, "兑换码已过期，请先编辑失效时间。")
    else:
        code.status = Status.WITHDRAWN if code.status == Status.PUBLISHED else Status.PUBLISHED
        code.save(update_fields=["status", "updated_at"])
        messages.success(request, f"{code.code} {code.get_status_display()}。")
    return redirect(reverse("codes", query=request.GET))
