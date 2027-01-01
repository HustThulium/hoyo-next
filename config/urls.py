from django.contrib import admin
from django.urls import path
from django.views.generic import RedirectView

from planner import codes, feedback, metrics, views
from planner.api import api, docs
from planner.timeline import timeline

urlpatterns = [
    path("", RedirectView.as_view(pattern_name="timeline", query_string=True)),
    path("hoyo_next/", timeline, name="timeline"),
    path("hoyo_next/admin/", views.board, name="board"),
    path("hoyo_next/admin/feedback/", feedback.inbox, name="inbox"),
    path("hoyo_next/admin/feedback/<int:pk>/", feedback.set_handled, name="set_handled"),
    path("hoyo_next/admin/codes/", codes.listing, name="codes"),
    path("hoyo_next/admin/codes/new/", codes.edit, name="code_new"),
    path("hoyo_next/admin/codes/<int:pk>/", codes.edit, name="code_edit"),
    path("hoyo_next/admin/codes/<int:pk>/status/", codes.change_status, name="code_status"),
    path("hoyo_next/admin/stats/", metrics.dashboard, name="stats"),
    path("hoyo_next/admin/status/<int:game_id>/", views.status, name="status"),
    path("hoyo_next/admin/status/shared/", views.status, {"game_id": None}, name="shared_status"),
    path("hoyo_next/admin/plan/<str:action>/", views.work, name="work"),
    path("hoyo_next/admin/event/<int:pk>/", views.work, {"action": "edit"}, name="edit"),
    path("hoyo_next/admin/event/<int:pk>/copy/", views.work, {"action": "copy"}, name="copy"),
    path("hoyo_next/admin/history/", views.journal, name="journal"),
    path("hoyo_next/admin/history/<int:pk>/", views.batch_detail, name="batch_detail"),
    path("hoyo_next/admin/event/<int:pk>/extend/", views.work, {"action": "extend"}, name="extend"),
    path("hoyo_next/admin/event/<int:pk>/cancel/", views.work, {"action": "cancel"}, name="cancel"),
    path("hoyo_next/admin/event/<int:pk>/delete/", views.work, {"action": "trash"}, name="trash"),
    path("hoyo_next/admin/event/<int:pk>/restore/", views.work, {"action": "restore"}, name="restore"),
    path("hoyo_next/admin/bin/", views.recycle_bin, name="recycle_bin"),
    path("hoyo_next/admin/setup/", views.setup, name="setup"),
    path("hoyo_next/admin/", admin.site.urls),
    path("hoyo_next/docs/", docs, name="api_docs"),
    path("hoyo_next/", api.urls),
]
