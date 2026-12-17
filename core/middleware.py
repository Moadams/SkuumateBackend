"""Request-level guards applied before authentication or upload parsing."""
import logging
import time
import uuid

from django.conf import settings
from django.http import JsonResponse

from core.logging import (
    annotate_request,
    request_user,
    reset_request_id,
    set_request_id,
)

request_logger = logging.getLogger("skuumate.requests")
audit_logger = logging.getLogger("skuumate.audit")


class RequestLoggingMiddleware:
    """Give every request an id and make server errors findable after the fact.

    * Assigns ``request.request_id``, exposes it as ``X-Request-ID`` and binds
      it to the logging context so every record written during the request
      carries the same id.
    * Writes one access line per request (method, path, status, duration).
    * Records handled 5xx responses that never raised an exception (DRF
      ``APIException`` with a 500 status, for example). Unhandled exceptions
      are logged with a full traceback by Django's ``django.request`` logger;
      this middleware annotates the request with the id and actor so that
      entry is still correlated.

    Request bodies and headers are never logged.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request_id = uuid.uuid4().hex
        request.request_id = request_id
        token = set_request_id(request_id)
        started = time.monotonic()

        try:
            response = self.get_response(request)
        except Exception:
            # Django logs the traceback; just attach the actor for that entry.
            annotate_request(request)
            raise
        finally:
            duration_ms = (time.monotonic() - started) * 1000
            reset_request_id(token)

        annotate_request(request)
        response["X-Request-ID"] = request_id

        status = response.status_code
        log_extra = {
            "request_id": request_id,
            "status_code": status,
            "duration_ms": duration_ms,
            "user_id": getattr(request, "_skuumate_user_id", None) or "-",
            "school_id": getattr(request, "_skuumate_school_id", None) or "-",
        }
        request_logger.info(
            "%s %s -> %s in %.1fms",
            request.method,
            request.get_full_path(),
            status,
            duration_ms,
            extra=log_extra,
        )

        # Unhandled exceptions (Django) and handled DRF 5xx responses are
        # already logged with a traceback; this only catches a 5xx response
        # that would otherwise leave no error entry at all.
        if status >= 500 and not getattr(request, "_skuumate_error_logged", False):
            request_logger.error(
                "Server error response: %s %s -> %s in %.1fms",
                request.method,
                request.get_full_path(),
                status,
                duration_ms,
                extra=log_extra,
            )

        return response


class AuditLogMiddleware:
    """Record one audit entry for every write request.

    Views that already write a structured entry through ``log_action`` set
    ``request._audit_logged``; those requests are skipped so the trail has one
    meaningful row instead of a structured row plus a generic duplicate.

    Everything about this middleware is best-effort: it never raises into the
    response path, never reads the body, and (unless ``AUDIT_LOG_ASYNC`` is
    off) persists through ``core.audit``'s background queue so it cannot add
    database latency to the request.
    """

    SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})
    EXCLUDED_PREFIXES = ("/media/", "/static/", "/admin/jsi18n/")
    ACTION_BY_METHOD = {
        "POST": "create",
        "PUT": "update",
        "PATCH": "update",
        "DELETE": "delete",
    }

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        started = time.monotonic()
        status_code = 500  # replaced by the real code; kept for unhandled errors
        response = None
        try:
            response = self.get_response(request)
            status_code = getattr(response, "status_code", 500)
            return response
        finally:
            try:
                self._record(
                    request,
                    status_code=status_code,
                    duration_ms=(time.monotonic() - started) * 1000,
                    response=response,
                )
            except Exception:
                # Auditing must never turn a successful request into a 500.
                audit_logger.exception(
                    "Could not queue a generic audit log entry."
                )

    def _record(self, request, status_code, duration_ms, response=None):
        method = request.method
        if method in self.SAFE_METHODS:
            return
        if getattr(request, "_audit_logged", False):
            return

        path = request.path or ""
        if path.startswith(self.EXCLUDED_PREFIXES):
            return

        # Imported only for requests that will actually be recorded.
        from core.audit import submit_audit_event
        from core.models import AuditLog
        from core.utils import get_client_ip

        user = request_user(request)
        actor_id = getattr(user, "pk", None) if user is not None else None
        school_id = getattr(user, "school_id", None) if user is not None else None

        match = getattr(request, "resolver_match", None)
        url_name = getattr(match, "url_name", None) if match is not None else None

        # Build a human-readable description.
        # Prefer the named URL if it describes the endpoint clearly.
        if url_name:
            resource_desc = url_name.replace("-", " ").title()
        else:
            # Fall back to the path, stripped of leading/trailing slashes.
            resource_desc = path.strip("/")

        # Try to extract the user‑visible error message from the response
        # so the audit log shows what the client actually received.
        error_msg = ""
        if response is not None and status_code >= 400:
            # DRF Response may have .data as a dict or str; try to get a short message.
            try:
                data = response.data
                if isinstance(data, dict):
                    # DRF commonly puts the message under the "detail" key.
                    error_msg = str(data.get("detail", ""))[:200]
                elif isinstance(data, str):
                    error_msg = data[:200]
            except Exception:
                pass

        # Append status‑code–specific context for common errors,
        # plus the extracted error message when available.
        status_context = ""
        if status_code >= 400:
            if status_code == 403:
                status_context = " - permission denied"
            elif status_code == 404:
                status_context = " - not found"
            elif status_code == 400:
                status_context = " - bad request"
            elif status_code == 500:
                status_context = " - server error"
            else:
                status_context = f" - {status_code}"
            # Append the extracted error message if we have one.
            if error_msg:
                status_context = f"{status_context} ({error_msg})"

        description = f"{method} {resource_desc}{status_context}"

        submit_audit_event(
            {
                "action": self.ACTION_BY_METHOD.get(
                    method, AuditLog.Action.OTHER
                ),
                "resource": url_name or path[:100],
                "resource_id": "",
                "description": description,
                "actor_id": actor_id,
                "school_id": school_id,
                "metadata": {},
                "ip_address": get_client_ip(request),
                "method": method[:10],
                "path": path[:255],
                "status_code": status_code,
                "request_id": getattr(request, "request_id", "") or "",
                "duration_ms": round(duration_ms, 1),
            }
        )


class RequestSizeLimitMiddleware:
    """Reject request bodies larger than ``MAX_REQUEST_BODY_SIZE``.

    Django spools large uploads to disk, so without a ceiling a single
    authenticated account (or an unauthenticated endpoint) can fill the
    hosting account's disk quota. The limit is checked from
    ``CONTENT_LENGTH``, before any parsing happens.
    """

    def __init__(self, get_response):
        self.get_response = get_response
        self.limit = int(getattr(settings, "MAX_REQUEST_BODY_SIZE", 0) or 0)

    def __call__(self, request):
        if self.limit:
            try:
                length = int(request.META.get("CONTENT_LENGTH") or 0)
            except (TypeError, ValueError):
                length = 0
            if length > self.limit:
                return JsonResponse(
                    {
                        "success": False,
                        "message": (
                            "Uploaded data is too large. "
                            f"Maximum request size is {self.limit // (1024 * 1024)} MB."
                        ),
                        "errors": {"detail": "request_too_large"},
                        "status_code": 413,
                    },
                    status=413,
                )
        return self.get_response(request)
