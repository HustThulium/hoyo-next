"""HTTP policy for the public API only. Admin and timeline requests bypass it."""
from contextlib import closing
from hashlib import sha256
from ipaddress import ip_address
import sqlite3
import time

from django.conf import settings
from django.http import HttpResponse, JsonResponse
from django.utils.cache import get_conditional_response
from django.utils.crypto import salted_hmac
from django.utils.http import quote_etag


def client_address(request):
    peer = request.META.get("REMOTE_ADDR", "")
    if peer in settings.API_TRUSTED_PROXIES:
        try:
            return str(ip_address(request.headers.get("X-Real-IP", "")))
        except ValueError:
            pass
    return peer


def consume(address, limit, *, scope="api-rate"):
    # Separate store so request counters never take a write lock on the planner.
    # The atomic increment is shared by all workers using the same volume.
    now = int(time.time())
    window = now // 60
    key = salted_hmac(scope, f"{window}:{address}", algorithm="sha256").hexdigest()
    with closing(sqlite3.connect(settings.API_RATE_FILE, timeout=2)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS hits (client TEXT PRIMARY KEY, minute INTEGER, n INTEGER)")
        db.execute("CREATE INDEX IF NOT EXISTS hits_minute ON hits(minute)")
        db.execute("DELETE FROM hits WHERE minute < ?", (window,))
        count = db.execute(
            "INSERT INTO hits VALUES (?, ?, 1) ON CONFLICT(client) DO UPDATE SET n = n + 1 "
            "WHERE n < ? RETURNING n", (key, window, limit),
        ).fetchone()
    return (limit - count[0] if count else -1), 60 - now % 60


class PublicAPI:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        path = request.path_info
        if not (path.startswith("/hoyo_next/api/") or path == "/hoyo_next/openapi.json"):
            return self.get_response(request)
        if request.method == "OPTIONS":
            response = HttpResponse(status=204)
            response["Access-Control-Allow-Methods"] = "GET, OPTIONS"
            response["Access-Control-Allow-Headers"] = "If-None-Match, Content-Type"
            response["Access-Control-Max-Age"] = "600"
        elif request.method != "GET":
            response = JsonResponse({"detail": "只支持 GET 请求。"}, status=405)
            response["Allow"] = "GET, OPTIONS"
        else:
            response = self.read(request)
        response["Access-Control-Allow-Origin"] = "*"
        response["Access-Control-Expose-Headers"] = "ETag, Retry-After, X-RateLimit-Limit, X-RateLimit-Remaining"
        response["Cache-Control"] = ("public, no-cache, must-revalidate"
                                     if response.status_code in (200, 304) else "no-store")
        return response

    def read(self, request):
        limit = settings.API_RATE_LIMIT
        try:
            remaining, retry = consume(client_address(request), limit)
        except sqlite3.Error:
            response = JsonResponse({"detail": "限流服务暂时不可用。"}, status=503)
            response["Retry-After"] = "5"
            return response
        if remaining < 0:
            response = JsonResponse({"detail": "请求过于频繁，请稍后重试。"}, status=429)
            response["Retry-After"] = str(retry)
        else:
            response = self.get_response(request)
            if response.status_code == 404:
                response = JsonResponse({"detail": "未找到公开资源。"}, status=404)
            if response.status_code == 200:
                # Validate the actual representation on every read. This also
                # covers time transitions, withdrawal and edits in other workers.
                etag = quote_etag(sha256(response.content).hexdigest())
                response["ETag"] = etag
                response = get_conditional_response(request, etag=etag, response=response)
        response["X-RateLimit-Limit"] = str(limit)
        response["X-RateLimit-Remaining"] = str(max(0, remaining))
        return response
