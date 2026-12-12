import json
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA = Path(os.getenv("HOYO_DATA", BASE_DIR / "data"))
DATA.mkdir(exist_ok=True)
SECRET_KEY = os.environ["HOYO_SECRET_KEY"]
DEBUG = os.getenv("HOYO_DEBUG") == "1"
ALLOWED_HOSTS = os.getenv("HOYO_HOSTS", "localhost,127.0.0.1").split(",")
PRIVATE_ADMIN = os.getenv("HOYO_PRIVATE_ADMIN") == "1"
# Different ports on the same loopback host share a cookie jar.
SESSION_COOKIE_NAME = "hoyo_live_session" if PRIVATE_ADMIN else "hoyo_session"
CSRF_COOKIE_NAME = "hoyo_live_csrf" if PRIVATE_ADMIN else "hoyo_csrf"
SESSION_COOKIE_PATH = CSRF_COOKIE_PATH = "/hoyo_next/admin/"
SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = os.getenv("HOYO_HTTPS") == "1"
ROOT_URLCONF = "config.urls"
LOGIN_URL = "/hoyo_next/admin/login/"
INSTALLED_APPS = [
    "django.contrib.admin", "django.contrib.auth", "django.contrib.contenttypes",
    "django.contrib.sessions", "django.contrib.messages", "django.contrib.staticfiles",
    "planner", "ninja",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "planner.public.PrivateAdmin",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "planner.metrics.RequestCounts",
    "planner.api_http.PublicAPI",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.request",
        "django.contrib.auth.context_processors.auth",
        "django.contrib.messages.context_processors.messages",
    ]},
}]
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation." + name} for name in (
        "UserAttributeSimilarityValidator", "MinimumLengthValidator",
        "CommonPasswordValidator", "NumericPasswordValidator",
    )
]
DATABASES = {"default": {
    "ENGINE": "django.db.backends.sqlite3", "NAME": DATA / "planner.sqlite3",
    "OPTIONS": {"timeout": 10, "transaction_mode": "IMMEDIATE"},
}}
LANGUAGE_CODE = "zh-hans"
TIME_ZONE = "Asia/Shanghai"
USE_TZ = True
STATIC_URL = "/hoyo_next/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
BRANDING = BASE_DIR / "branding"
STATICFILES_DIRS = [("games", BRANDING / "icons")]
SITE = json.loads((BRANDING / "site.json").read_text(encoding="utf-8")) if (BRANDING / "site.json").exists() else {}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
API_RATE_LIMIT = int(os.getenv("HOYO_API_RATE_LIMIT", "60"))
if not 1 <= API_RATE_LIMIT <= 2**31 - 1:
    raise ValueError("HOYO_API_RATE_LIMIT 必须是正整数且不超过 2147483647")
API_RATE_FILE = DATA / "api-rate.sqlite3"
STATS_FILE = DATA / "stats.sqlite3"
BACKUP_HOUR = int(os.getenv("HOYO_BACKUP_HOUR", "4"))
if not 0 <= BACKUP_HOUR <= 23:
    raise ValueError("HOYO_BACKUP_HOUR 必须为 0 至 23")
LOGGING = {
    "version": 1, "disable_existing_loggers": False,
    "formatters": {"ops": {"format": "%(asctime)s %(levelname)s %(name)s %(message)s"}},
    "handlers": {"ops": {"class": "logging.StreamHandler", "formatter": "ops"}},
    "loggers": {"hoyo": {"handlers": ["ops"], "level": "INFO", "propagate": False}},
}
API_TRUSTED_PROXIES = {ip.strip() for ip in os.getenv("HOYO_API_TRUSTED_PROXIES", "").split(",") if ip.strip()}
