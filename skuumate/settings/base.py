import logging
from datetime import timedelta
from pathlib import Path

from decouple import config

BASE_DIR = Path(__file__).resolve().parent.parent.parent

SECRET_KEY = config("SECRET_KEY")
ALLOWED_HOSTS = config("ALLOWED_HOSTS", default="127.0.0.1").split(",")

# Reject oversized request bodies before Django spools them to disk. Bulk
# student imports (workbook + photo ZIP) are the largest legitimate payloads.
MAX_REQUEST_BODY_SIZE = config(
    "MAX_REQUEST_BODY_SIZE", default=50 * 1024 * 1024, cast=int
)

# ── Audit trail ────────────────────────────────────────────────────────────
# Generic write-request entries are queued and written by a daemon thread so
# the API response is never waiting on an audit insert. Set to False only in
# environments that need synchronous writes (tests do this already).
AUDIT_LOG_ASYNC = config("AUDIT_LOG_ASYNC", default=True, cast=bool)
# Bounded queue: when the writer cannot keep up, events are dropped instead of
# letting request threads block on audit persistence.
AUDIT_LOG_QUEUE_SIZE = config("AUDIT_LOG_QUEUE_SIZE", default=1000, cast=int)
# Retention for the purge_audit_logs management command (run daily via cron).
AUDIT_LOG_RETENTION_DAYS = config(
    "AUDIT_LOG_RETENTION_DAYS", default=90, cast=int
)

# ─── Application definition ────────────────────────────────────────
DJANGO_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
]

THIRD_PARTY_APPS = [
    "rest_framework",
    "rest_framework_simplejwt",
    "rest_framework_simplejwt.token_blacklist",
    "corsheaders",
    "django_filters",
]

LOCAL_APPS = [
    "core",
    "accounts",
    "schools",
    "academics",
    "students",
    "attendance",
    "exams",
    "finance",
    "subscriptions",
    "staff",
    "communications",
    "dashboard",
    "platform_rbac",
    "integrations",
    "guardian"
]

INSTALLED_APPS = DJANGO_APPS + THIRD_PARTY_APPS + LOCAL_APPS

MIDDLEWARE = [
    "core.middleware.RequestLoggingMiddleware",
    # Must sit inside RequestLoggingMiddleware (it reads request.request_id)
    # and outside SubscriptionMiddleware so it still records denied writes.
    "core.middleware.AuditLogMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "core.middleware.RequestSizeLimitMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "subscriptions.middleware.SubscriptionMiddleware",
]

ROOT_URLCONF = "skuumate.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "core" / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "skuumate.wsgi.application"

# ─── Password validation ───────────────────────────────────────────
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# ─── Internationalization ──────────────────────────────────────────
LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

# ─── Static & Media ────────────────────────────────────────────────
STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"

MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
AUTH_USER_MODEL = "accounts.User"

# ─── Django REST Framework ─────────────────────────────────────────
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": (
        "accounts.authentication.SchoolJWTAuthentication",
    ),
    "DEFAULT_PERMISSION_CLASSES": (
        "rest_framework.permissions.IsAuthenticated",
    ),
    "DEFAULT_RENDERER_CLASSES": (
        "rest_framework.renderers.JSONRenderer",
    ),
    "NON_FIELD_ERRORS_KEY": "errors",
    "EXCEPTION_HANDLER": "core.exceptions.custom_exception_handler",
    "DEFAULT_PAGINATION_CLASS": "core.pagination.StandardPagination",
    "PAGE_SIZE": 10,
    # Number of trusted reverse-proxy hops in front of the app. DRF uses it
    # to read the real client address from X-Forwarded-For; without it every
    # user behind the proxy shares one throttle bucket. Raise to 2 only when
    # a CDN sits in front of the web server.
    "NUM_PROXIES": config("NUM_PROXIES", default=1, cast=int),
    "DEFAULT_FILTER_BACKENDS": [
        "django_filters.rest_framework.DjangoFilterBackend",
        "rest_framework.filters.SearchFilter",
        "rest_framework.filters.OrderingFilter",
    ],
    "DEFAULT_THROTTLE_CLASSES": [
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
    ],
    "DEFAULT_THROTTLE_RATES": {
        "anon": "50/hour",
        "user": "500/hour",
        "private_media": "3000/hour",
        "student_verify": "600/hour",
        "guardian_students": "600/hour",
        # Public auth endpoints. These replace (not add to) the default anon
        # throttle. Login is keyed per (client IP, email) and uses a short
        # window, so one account or one NAT address cannot lock out everyone
        # and a tripped limit clears in seconds rather than a minute.
        "login": config("LOGIN_THROTTLE_RATE", default="10/15sec"),
        "password_reset": "10/hour",
        "password_reset_confirm": "30/hour",
        "school_registration": "10/hour",
        "impersonation": "30/hour",
        # Cross-school platform directories (students/staff) are heavier
        # reads than a single school's list, so they get their own budget.
        "platform_directory": "600/hour",
    },
}

# ─── JWT ───────────────────────────────────────────────────────────
SIMPLE_JWT = {
    "CHECK_REVOKE_TOKEN": True,
    "TOKEN_REFRESH_SERIALIZER": "accounts.serializers.SchoolTokenRefreshSerializer",
    "ACCESS_TOKEN_LIFETIME": timedelta(hours=8),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=7),
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
    "AUTH_HEADER_TYPES": ("Bearer",),
    "USER_ID_FIELD": "id",
    "USER_ID_CLAIM": "user_id",
}

# Impersonation tokens are deliberately short-lived support sessions and are
# capped again on every refresh in accounts.serializers.
IMPERSONATION_ACCESS_TOKEN_LIFETIME = timedelta(minutes=30)
IMPERSONATION_REFRESH_TOKEN_LIFETIME = timedelta(hours=2)

# ─── Email ─────────────────────────────────────
DEFAULT_FROM_EMAIL = config("DEFAULT_FROM_EMAIL", default="SkuuMate <noreply@skuumate.com>")
FRONTEND_URL = config("FRONTEND_URL", default="http://localhost:3000")
EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
EMAIL_HOST = config("EMAIL_HOST")
EMAIL_PORT = config("EMAIL_PORT", default=587, cast=int)
EMAIL_USE_TLS = config("EMAIL_USE_TLS", default=True, cast=bool)
EMAIL_USE_SSL = config("EMAIL_USE_SSL", default=False, cast=bool)
EMAIL_HOST_USER = config("EMAIL_HOST_USER")
EMAIL_HOST_PASSWORD = config("EMAIL_HOST_PASSWORD")

# ─── Third-party integrations (payment / SMS / email) ──────────────
# "simulate"  → SimulatedProvider classes print to the console (development).
# "live"      → real provider classes (Paystack/Stripe/Twilio/SMTP/...).
INTEGRATION_MODE = config("INTEGRATION_MODE", default="simulate")

# Payment
PAYSTACK_SECRET_KEY = config("PAYSTACK_SECRET_KEY", default="")
PAYSTACK_PUBLIC_KEY = config("PAYSTACK_PUBLIC_KEY", default="")
STRIPE_SECRET_KEY = config("STRIPE_SECRET_KEY", default="")
STRIPE_PUBLISHABLE_KEY = config("STRIPE_PUBLISHABLE_KEY", default="")
STRIPE_WEBHOOK_SECRET = config("STRIPE_WEBHOOK_SECRET", default="")

# SMS
MNOTIFY_API_KEY = config("MNOTIFY_API_KEY", default="")
MNOTIFY_SENDER_ID = config("MNOTIFY_SENDER_ID", default="SKUUMATE")
ARKESEL_API_KEY = config("ARKESEL_API_KEY", default="")
ARKESEL_SENDER = config("ARKESEL_SENDER", default="SKUUMATE")

# System-wide SMS sender, used when a school has no active SMS provider of its
# own. One of: arkesel | mnotify | twilio | africas_talking | simulate.
# Credentials come from the provider-specific settings above.
SMS_PROVIDER = config("SMS_PROVIDER", default="arkesel")

# Email
SENDGRID_API_KEY = config("SENDGRID_API_KEY", default="")
MAILGUN_API_KEY = config("MAILGUN_API_KEY", default="")
MAILGUN_DOMAIN = config("MAILGUN_DOMAIN", default="")

# ─── Report distribution (guardian email + SMS) ─────────────────────
# The queue is drained by ``manage.py dispatch_report_deliveries`` from cron.
REPORT_DISTRIBUTION = {
    "MAX_ATTEMPTS": 5,
    "BACKOFF_MINUTES": [1, 5, 15, 60, 360],
    "BATCH_SIZE": 25,
    "LOCK_TTL_MINUTES": 15,
    "TIME_BUDGET_SECONDS": 50,
    "SMS_MAX_LENGTH": 320,
    "SMS_INCLUDE_REMARKS": True,
    # Adjust the path to match the guardian portal's report route.
    "REPORT_CARD_URL_TEMPLATE": (
        "{frontend_url}/guardian/reports"
    ),
}

# ── Broadcast notifications (guardians + staff) ─────────────────────
# One SMS credit covers one 160-character segment. Longer messages consume
# one credit per segment per recipient. The queue is drained by
# ``manage.py dispatch_notifications`` from cron.
BROADCAST_NOTIFICATIONS = {
    "MAX_ATTEMPTS": 5,
    "BACKOFF_MINUTES": [1, 5, 15, 60, 360],
    "BATCH_SIZE": 25,
    "LOCK_TTL_MINUTES": 15,
    "TIME_BUDGET_SECONDS": 50,
    "SMS_CHARS_PER_CREDIT": 160,
}

# ─── Cache (overridden per environment) ────────────────────────────
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "unique-snowflake",
    }
}

# ─── Logging ───────────────────────────────────────────────────────
# logs/app.log    → everything at LOG_LEVEL and above (one line per request)
# logs/errors.log → ERROR and above: unhandled exceptions with tracebacks,
#                   handled 5xx responses and Django security warnings.
# Every line carries request_id/user/school; the same request id is returned
# to the client as X-Request-ID so a reported failure can be traced.
LOGS_DIR = BASE_DIR / "logs"
LOGS_DIR.mkdir(parents=True, exist_ok=True)

LOG_LEVEL = config("LOG_LEVEL", default="INFO").upper()

LOGGING = {
    "version": 1,
    # Keep third-party loggers (sentry_sdk, whitenoise, ...) working.
    "disable_existing_loggers": False,
    "formatters": {
        "verbose": {
            "format": (
                "{levelname} {asctime} {name} "
                "[request_id={request_id} user={user_id} school={school_id}] "
                "{message}"
            ),
            "style": "{",
        },
    },
    "filters": {
        "request_context": {"()": "core.logging.RequestContextFilter"},
    },
    "handlers": {
        "app_file": {
            "level": LOG_LEVEL,
            "class": "logging.handlers.RotatingFileHandler",
            "filename": str(LOGS_DIR / "app.log"),
            "maxBytes": 10 * 1024 * 1024,
            "backupCount": 5,
            "formatter": "verbose",
            "filters": ["request_context"],
            "encoding": "utf-8",
        },
        "error_file": {
            "level": "ERROR",
            "class": "logging.handlers.RotatingFileHandler",
            "filename": str(LOGS_DIR / "errors.log"),
            "maxBytes": 10 * 1024 * 1024,
            "backupCount": 5,
            "formatter": "verbose",
            "filters": ["request_context"],
            "encoding": "utf-8",
        },
        "console": {
            "level": "ERROR",
            "class": "logging.StreamHandler",
            "formatter": "verbose",
            "filters": ["request_context"],
        },
    },
    "loggers": {
        "django": {
            "handlers": ["error_file", "console"],
            "level": "ERROR",
            "propagate": False,
        },
        "django.request": {
            "handlers": ["error_file", "console"],
            "level": "ERROR",
            "propagate": False,
        },
        "django.security": {
            "handlers": ["error_file", "console"],
            "level": "WARNING",
            "propagate": False,
        },
        "django.server": {
            "handlers": ["console"],
            "level": "INFO",
            "propagate": False,
        },
        "django.db.backends": {
            "handlers": [],
            "level": "CRITICAL",
            "propagate": False,
        },
        "skuumate": {
            "handlers": ["app_file", "error_file", "console"],
            "level": LOG_LEVEL,
            "propagate": False,
        },
    },
    "root": {
        "handlers": ["app_file", "error_file", "console"],
        "level": "WARNING",
    },
}

PASSWORD_RESET_TIMEOUT = 900

# ─── Sentry (optional error reporting) ─────────────────────────────
# Errors are always written to logs/errors.log; Sentry adds alerting and
# aggregation. Override SENTRY_DSN in the environment (or set it to an empty
# value to disable reporting) and rotate the key if it is ever exposed.
SENTRY_DSN = config(
    "SENTRY_DSN",
    default=(
        "https://f755233bebde03ebe75cdc12d546de34@o4511037029220352."
        "ingest.us.sentry.io/4512550667878400"
    ),
)

if SENTRY_DSN and config("APP_ENV", default="").strip().lower() != "testing":
    try:
        import sentry_sdk
        from sentry_sdk.integrations.django import DjangoIntegration

        sentry_sdk.init(
            dsn=SENTRY_DSN,
            environment=config("APP_ENV", default="localdev"),
            integrations=[DjangoIntegration()],
            traces_sample_rate=config(
                "SENTRY_TRACES_SAMPLE_RATE", default=0.0, cast=float
            ),
        )
    except Exception:  # pragma: no cover - telemetry must never block startup
        logging.getLogger("skuumate").exception("Sentry initialisation failed")
