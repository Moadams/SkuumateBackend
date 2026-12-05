"""Request-correlated logging helpers.

Every request gets an id that appears in each log line written while the
request is being handled, and in the ``X-Request-ID`` response header. When a
500 is reported by a user, that id is enough to find the matching traceback in
``logs/errors.log`` without guessing.

The helpers here deliberately avoid touching the request body or auth
headers, so no secrets can leak into a log line.
"""
import contextvars
import logging

# Request id for the current thread/async task. Set by RequestLoggingMiddleware.
_request_id = contextvars.ContextVar("skuumate_request_id", default=None)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(f"skuumate.{name}")


def get_request_id():
    return _request_id.get()


def set_request_id(value):
    """Bind a request id to the current context; returns a reset token."""
    return _request_id.set(value)


def reset_request_id(token):
    try:
        _request_id.reset(token)
    except (LookupError, ValueError):
        # Token from another context (e.g. async). Nothing to reset.
        pass


def unwrap_request(request):
    """Return the underlying Django request for a DRF ``Request``."""
    return getattr(request, "_request", request)


def request_user(request):
    """Best-effort actor for a request, without causing extra DB queries.

    ``SubscriptionMiddleware`` authenticates the bearer token before the view
    runs and caches the result on the request, so prefer that. Fall back to
    ``request.user`` for session-authenticated requests.

    Never raises: this runs while an error is being reported, and a second
    exception (for example because the database is down) must not mask the
    original one.
    """
    if request is None:
        return None

    try:
        cached = getattr(request, "_skuumate_jwt_user", None)
        if isinstance(cached, tuple) and cached:
            return cached[0]
        if cached is not None and not isinstance(cached, tuple):
            return cached

        user = getattr(request, "user", None)
        if user is not None and getattr(user, "is_authenticated", False):
            return user
    except Exception:
        return None
    return None


def annotate_request(request, user=None):
    """Store actor ids on the Django request for ``RequestContextFilter``.

    DRF authenticates the *wrapped* request, while Django's own
    ``django.request`` logger only sees the underlying one. Writing the ids
    onto the underlying request makes them available even after the DRF
    request has gone out of scope, including while Django logs an unhandled
    exception.
    """
    django_request = unwrap_request(request)
    if user is None:
        user = request_user(request)
    if user is None:
        return django_request

    django_request._skuumate_user_id = getattr(user, "id", None)
    django_request._skuumate_school_id = getattr(user, "school_id", None)
    return django_request


def mark_error_logged(request):
    """Flag a server error as already logged, to avoid duplicate entries.

    DRF's exception handler logs 5xx responses that never raised (for example
    ``APIException`` with ``status_code = 500``). Django's
    ``django.request`` logger logs unhandled exceptions. Marking the request
    lets ``RequestLoggingMiddleware`` avoid logging the same handled 5xx a
    second time.
    """
    if request is None:
        return
    try:
        unwrap_request(request)._skuumate_error_logged = True
    except Exception:
        pass


def mark_exception_request(sender, request=None, **kwargs):
    """Receiver for ``got_request_exception``.

    Django has already logged the traceback for this request (or will
    imminently). Mark it so the middleware does not add a second error entry;
    the normal access line is still written.
    """
    if request is None:
        return
    try:
        request._skuumate_error_logged = True
    except Exception:
        pass


class RequestContextFilter(logging.Filter):
    """Add request id / actor ids to every record so the formatter is safe.

    Values come from the log call's ``extra`` first, then from the Django
    request attached by ``django.request``, then from the context variable set
    by ``RequestLoggingMiddleware``.
    """

    def filter(self, record):
        request = getattr(record, "request", None)

        request_id = getattr(record, "request_id", None)
        if not request_id:
            request_id = getattr(request, "request_id", None) or get_request_id()

        user_id = getattr(record, "user_id", None)
        if not user_id:
            user_id = getattr(request, "_skuumate_user_id", None)

        school_id = getattr(record, "school_id", None)
        if not school_id:
            school_id = getattr(request, "_skuumate_school_id", None)

        record.request_id = request_id or "-"
        record.user_id = user_id or "-"
        record.school_id = school_id or "-"
        return True
