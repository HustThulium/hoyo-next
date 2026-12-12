from django.db import migrations


def seed(apps, schema_editor):
    Game, Kind, Rule = [apps.get_model("planner", model) for model in ("Game", "Kind", "Rule")]
    kinds = {code: Kind.objects.create(code=code, name=name) for code, name in (
        ("update", "版更"), ("preview", "前瞻"), ("art", "立绘"), ("pool", "卡池"), ("other", "其他"),
    )}
    for name in ["原神", "崩坏：星穹铁道", "绝区零", "崩坏3", "星布谷地"]:
        game = Game.objects.create(name=name)
        for label, code, days, clock, mode, offset, end in [
            ("新角色立绘", "art", -16, "12:00", "manual", 0, None),
            ("版本前瞻", "preview", -12, "20:00", "manual", 0, None),
            ("上半卡池", "pool", 0, "11:00", "release", 21, "14:59"),
            ("下半卡池", "pool", 21, "18:00", "next", -1, "15:00"),
        ]:
            Rule.objects.create(game=game, kind=kinds[code], name=label, offset=days, clock=clock,
                                end_mode=mode, end_offset=offset, end_clock=end)


class Migration(migrations.Migration):
    dependencies = [("planner", "0001_initial")]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
