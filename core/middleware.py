"""Request-level guards applied before authentication or upload parsing."""
import logging
import time
import uuid

from django.conf import settings
from django.http import JsonResponse

from core.logging import (
    annotate_request,
    reset_request_id,
    set_request_id,
)

request_logger = logging.getLogger("skuumate.requests")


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
