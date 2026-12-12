from django.contrib import admin
from .models import Game, Kind, Rule, Tag

admin.site.site_header = "HoYo Next · 排期管理"
admin.site.site_title = "HoYo Next"
admin.site.site_url = "/hoyo_next/admin/"
admin.site.register([Game, Tag])


@admin.register(Kind)
class KindAdmin(admin.ModelAdmin):
    list_display = ("name", "code")

    def get_readonly_fields(self, request, obj=None):
        return ("code",) if obj else ()

    def has_delete_permission(self, request, obj=None):
        return bool(obj and obj.code != "update") and super().has_delete_permission(request, obj)


@admin.register(Rule)
class RuleAdmin(admin.ModelAdmin):
    list_display = ("name", "game", "kind", "offset", "clock", "end_mode", "end_offset")
    list_filter = ("game",)

    def get_readonly_fields(self, request, obj=None):
        return ("game",) if obj else ()
