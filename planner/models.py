from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q


class Named(models.Model):
    name = models.CharField("名称", max_length=40, unique=True)

    class Meta:
        abstract = True
        ordering = ("id",)

    def __str__(self):
        return self.name


class Game(Named):
    class Meta(Named.Meta):
        verbose_name = verbose_name_plural = "游戏"


class Kind(Named):
    code = models.SlugField("标识", unique=True)

    class Meta(Named.Meta):
        verbose_name = verbose_name_plural = "事件类型"


class Tag(Named):
    class Meta(Named.Meta):
        verbose_name = verbose_name_plural = "标签"


class End(models.TextChoices):
    MANUAL = "manual", "手动填写或待定"
    START = "start", "相对本次开始"
    RELEASE = "release", "相对本版本更新"
    NEXT = "next", "相对下一版更新"


class Rule(models.Model):
    game = models.ForeignKey(Game, models.CASCADE, verbose_name="游戏")
    name = models.CharField("模板项名称", max_length=60)
    kind = models.ForeignKey(Kind, models.PROTECT, verbose_name="类型", limit_choices_to=~Q(code="update"))
    offset = models.IntegerField("距版本更新天数", default=0)
    clock = models.TimeField("开始时刻", null=True, blank=True)
    end_mode = models.CharField("结束依据", choices=End, max_length=12, default=End.MANUAL)
    end_offset = models.IntegerField("结束偏移天数", default=0)
    end_clock = models.TimeField("结束时刻", null=True, blank=True)

    def __str__(self):
        return self.name

    class Meta:
        verbose_name = verbose_name_plural = "排期模板项"
        constraints = [models.UniqueConstraint(fields=["game", "name"], name="game_rule")]


class Removal(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    root_id = models.PositiveBigIntegerField()
    successor_id = models.PositiveBigIntegerField(null=True)
    successor_offset = models.IntegerField(null=True)


class ChangeBatch(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    label = models.CharField(max_length=160)
    before = models.JSONField()
    after = models.JSONField()
    dependencies = models.JSONField(default=dict)
    merged = models.JSONField(default=dict)
    undo_of = models.OneToOneField("self", models.PROTECT, related_name="reversal", null=True)


class ActiveEvents(models.Manager):
    def get_queryset(self):
        return super().get_queryset().filter(removal__isnull=True)


class Event(models.Model):
    objects = ActiveEvents()
    all_objects = models.Manager()
    removal = models.ForeignKey(Removal, models.PROTECT, null=True, blank=True)
    game = models.ForeignKey(Game, models.PROTECT, null=True, blank=True)
    kind = models.ForeignKey(Kind, models.PROTECT)
    title = models.CharField(max_length=120)
    version = models.CharField(max_length=24, blank=True)
    # Only releases have a version. Linked items point to their release via source.
    source = models.ForeignKey("self", models.PROTECT, null=True, blank=True, related_name="children")
    rule = models.ForeignKey(Rule, models.PROTECT, null=True, blank=True)
    series = models.UUIDField(null=True, blank=True)
    position = models.PositiveIntegerField(default=0)
    offset = models.IntegerField(default=0)
    day = models.DateField()
    clock = models.TimeField(null=True, blank=True)
    locked = models.BooleanField(default=False)
    end_mode = models.CharField(choices=End, default=End.MANUAL, max_length=12)
    end_offset = models.IntegerField(default=0)
    end_day = models.DateField(null=True, blank=True)
    end_clock = models.TimeField(null=True, blank=True)
    end_locked = models.BooleanField(default=False)
    official = models.BooleanField(default=False)
    tags = models.ManyToManyField(Tag, blank=True)
    characters = models.JSONField(default=list, blank=True)
    note = models.TextField(blank=True)
    link = models.URLField(blank=True)
    published = models.BooleanField(default=False)
    cancelled = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.title

    @property
    def follows_release(self):
        # Keep the stored fields empty. A calculated date must never turn into
        # a fixed deadline on confirmation, editing, restore or batch undo.
        return bool(self.version) and self.end_mode == End.MANUAL and self.end_day is None

    def finish(self, following):
        if self.follows_release:
            if following and not following.cancelled:
                return following.day, following.clock
            return None, None
        return self.end_day, self.end_clock

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(game__isnull=False) | Q(version="", rule__isnull=True, end_mode__in=[End.MANUAL, End.START]),
                name="shared_events_not_releases",
            ),
            models.UniqueConstraint(fields=["game", "version"], condition=~Q(version="") & Q(removal=None), name="game_version"),
            models.UniqueConstraint(fields=["source"], condition=~Q(version="") & Q(removal=None), name="one_successor"),
            models.UniqueConstraint(fields=["source", "rule"], condition=Q(removal=None), name="once_per_version"),
            models.UniqueConstraint(fields=["series", "position"], name="once_per_position"),
        ]

    def clean(self):
        if self.end_day and (self.end_day < self.day or
                (self.end_day == self.day and self.clock and self.end_clock and self.end_clock < self.clock)):
            raise ValidationError(f"{self.title} 的结束时间早于开始时间。")
        if self.end_mode == End.MANUAL and self.end_clock and not self.end_day:
            raise ValidationError("手动指定结束时刻时也需要填写结束日期。")
        if self.end_mode in (End.RELEASE, End.NEXT) and not self.rule_id:
            raise ValidationError("版本相对结束时间只适用于版本关联事件。")
