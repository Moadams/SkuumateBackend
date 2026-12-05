from .base import *

DEBUG = True

ALLOWED_HOSTS = ["*"]

# ─── Database ──────────────────────────────────────────────────────
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",
    }
}

# ─── Email — print to console ──────────────────────────────────────
# EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"

# ─── CORS — allow local dev servers ────────────────────────────────
CORS_ALLOW_ALL_ORIGINS = True

# ─── DRF — enable browsable API in dev ─────────────────────────────
REST_FRAMEWORK["DEFAULT_RENDERER_CLASSES"] = (
    "rest_framework.renderers.JSONRenderer",
    "rest_framework.renderers.BrowsableAPIRenderer",
)

# ─── Logging — verbose in development ──────────────────────────────
# app.log already gets INFO+; also surface it on the console so a failing
# request can be read without tailing a file.
LOGGING["handlers"]["console"]["level"] = "INFO"

# ─── Debug toolbar (optional) ──────────────────────────────────────
try:
    import debug_toolbar  # noqa: F401
    INSTALLED_APPS += ["debug_toolbar"]
    MIDDLEWARE.insert(0, "debug_toolbar.middleware.DebugToolbarMiddleware")
    INTERNAL_IPS = ["127.0.0.1"]
except ImportError:
    pass


PAYMENT_GATEWAY = config("PAYMENT_GATEWAY", default="simulator")
