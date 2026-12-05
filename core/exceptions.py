import logging

from rest_framework.views import exception_handler

from core.logging import annotate_request, mark_error_logged

logger = logging.getLogger("skuumate.errors")


def _log_server_error(exc, request, response):
    """Log a 5xx that DRF converted into a response instead of re-raising.

    Unhandled exceptions are logged with a traceback by Django's
    ``django.request`` logger; this path is for ``APIException`` subclasses
    (and similar) that set a 5xx status, which never reach that logger.
    """
    django_request = annotate_request(request)
    path = getattr(django_request, "path", "-")
    method = getattr(django_request, "method", "-")
    logger.error(
        "Server error: %s %s -> %s (%s)",
        method,
        path,
        response.status_code,
        exc.__class__.__name__,
        exc_info=exc,
        extra={
            "status_code": response.status_code,
            "request_id": getattr(django_request, "request_id", None),
            "user_id": getattr(django_request, "_skuumate_user_id", None),
            "school_id": getattr(django_request, "_skuumate_school_id", None),
        },
    )
    mark_error_logged(django_request)


def custom_exception_handler(exc, context):
    response = exception_handler(exc, context)
    request = context.get("request")

    if request is not None:
        # Make sure the ids are on the underlying request even though the
        # view failed before the middleware could annotate it.
        annotate_request(request)

    if response is not None:
        error_payload = {
            "success": False,
            "message": "An error occurred.",
            "errors": response.data,
            "status_code": response.status_code,
        }

        # Try to pull a clean top-level message
        if isinstance(response.data, dict):
            non_field = response.data.get("errors") or response.data.get("detail")
            if non_field:
                if isinstance(non_field, list):
                    error_payload["message"] = str(non_field[0])
                else:
                    error_payload["message"] = str(non_field)

        if response.status_code >= 500:
            _log_server_error(exc, request, response)
            request_id = getattr(
                getattr(request, "_request", request), "request_id", None
            )
            if request_id:
                error_payload["message"] = (
                    "An unexpected error occurred. "
                    f"Reference: {request_id}"
                )
                error_payload["errors"] = {
                    "detail": "internal_server_error",
                    "request_id": request_id,
                }

        response.data = error_payload

    return response


class PaymentGatewayError(Exception):
    """Raised when a payment gateway rejects or fails a purchase."""


class UniqueConstraintError(Exception):
    """Raised when a unique constraint is violated in the database."""
