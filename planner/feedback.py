"""Anonymous timeline submissions and the private staff inbox."""
import json
import re
import sqlite3

from django.conf import settings
from django.core.paginator import Paginator
from django.db import transaction
from django.http import HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST, require_safe

from .api_http import client_address, consume
from .models import Feedback
from .public import active_codes, published_codes, published_events
from .views import staff

MAX_BODY_BYTES = 32 * 1024


def resolve_target(target):
    if re.fullmatch(r"event:[1-9][0-9]{0,18}", target):
        event = published_events().select_related("game").filter(pk=int(target[6:])).first()
        if event:
            when = event.day.isoformat()
            if event.clock:
                when += event.clock.strftime(" %H:%M")
            return {"event": event, "target_label": f"{when} · {event.game or '通用事件'} · {event.title}"}
    elif re.fullmatch(r"code:[0-9a-f]{32}", target):
        code = (active_codes(published_codes([]), timezone.now())
                .select_related("game").filter(copy_key=target[5:]).first())
        if code:
            return {"code": code, "target_label": f"{code.game} · {code.code}"}


def submit(request):
    # Public traffic has no cookies or session authority. Require a same-origin
    # JSON fetch with a custom header. Never enable CORS for this form.
    scheme = request.scheme
    if request.META.get("REMOTE_ADDR") in settings.API_TRUSTED_PROXIES:
        scheme = request.headers.get("X-Forwarded-Proto", scheme)
    if (request.headers.get("Origin") != f"{scheme}://{request.get_host()}" or
            request.headers.get("X-HoYo-Feedback") != "1"):
        return JsonResponse({"detail": "请从日程页面提交。"}, status=403)
    if request.content_type != "application/json":
        return JsonResponse({"detail": "提交格式不正确。"}, status=415)
    try:
        remaining, retry = consume(client_address(request), 5, scope="feedback-rate")
    except sqlite3.Error:
        return JsonResponse({"detail": "暂时无法提交，请稍后重试。"}, status=503)
    if remaining < 0:
        return JsonResponse({"detail": f"提交过于频繁，请在 {retry} 秒后重试。"}, status=429,
                            headers={"Retry-After": str(retry)})
    body = request.read(MAX_BODY_BYTES + 1)
    if len(body) > MAX_BODY_BYTES:
        return JsonResponse({"detail": "内容过长，请控制在 2000 字以内。"}, status=413)
    try:
        data = json.loads(body.decode("utf-8"))
        if not isinstance(data, dict) or data.keys() - {"kind", "target", "message"}:
            raise ValueError
        kind, target, message = data.get("kind"), data.get("target", ""), data.get("message")
        if (kind not in Feedback.Kind.values or not isinstance(target, str) or
                not isinstance(message, str) or (kind == Feedback.Kind.MESSAGE and target)):
            raise ValueError
        message.encode("utf-8")  # Reject unpaired surrogates before writing to SQLite.
    except (ValueError, RecursionError):
        return JsonResponse({"detail": "提交内容不正确，请检查后重试。"}, status=400)
    if not message.strip() or "\0" in message or len(message) > 2000:
        return JsonResponse({"detail": "请填写 1 至 2000 字的有效内容。"}, status=400)
    with transaction.atomic():
        fields = resolve_target(target) if target else {}
        if fields is None:
            return JsonResponse({"detail": "所选条目已不可用，请重新选择或取消关联后提交。"}, status=409)
        Feedback.objects.create(kind=kind, message=message.strip(), **fields)
    return JsonResponse({"ok": True}, status=201)


@staff
@require_safe
def inbox(request):
    items = Feedback.objects.select_related("event").order_by("-pk")
    kind = request.GET.get("kind")
    state = request.GET.get("state")
    if kind in Feedback.Kind.values:
        items = items.filter(kind=kind)
    if state in ("open", "done"):
        items = items.filter(handled=state == "done")
    return render(request, "planner/inbox.html", {
        "heading": "纠错与反馈", "kinds": Feedback.Kind.choices, "kind": kind, "state": state,
        "page": Paginator(items, 20).get_page(request.GET.get("page")),
    })


@staff
@require_POST
def set_handled(request, pk):
    value = request.POST.get("handled")
    if value not in ("0", "1"):
        return HttpResponseBadRequest()
    item = get_object_or_404(Feedback, pk=pk)
    item.handled = value == "1"
    item.save(update_fields=["handled"])
    return redirect(reverse("inbox", query=request.GET))
