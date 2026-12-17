"""Best-effort audit trail for failed attendance-marking requests."""
import logging

from core.audit import submit_audit_event
from core.logging import request_user, unwrap_request
from core.models import AuditLog
from core.utils import get_client_ip, sanitize_audit_payload

logger = logging.getLogger("skuumate.audit")


def _error_detail(exc):
    """Return a compact, JSON-safe description of an exception."""
    detail = getattr(exc, "detail", None)
    if detail is None:
        return str(exc)
    if isinstance(detail, (dict, list, tuple)):
        return sanitize_audit_payload(detail)
    return str(detail)


def log_attendance_mark_error(request, exc):
    """Record one error entry without delaying or failing the API response.

    ``AuditLogMiddleware`` normally records a generic row for every write
    request. Marking this request as already audited keeps the trail to one
    useful entry that includes the rejection reason and request context.
    """
    try:
        user = request_user(request)
        data = getattr(request, "data", None)
        if not isinstance(data, dict):
            data = {}

        records = data.get("records")
        record_count = len(records) if isinstance(records, list) else None
        error = _error_detail(exc)
        status_code = getattr(exc, "status_code", 500)

        payload = {
            "action": AuditLog.Action.ERROR,
            "resource": "AttendanceMark",
            "resource_id": str(data.get("class_id") or "")[:100],
            "description": f"Attendance marking failed ({status_code}): {error}"[:1000],
            "metadata": sanitize_audit_payload(
                {
                    "class_id": data.get("class_id"),
                    "term_id": data.get("term_id"),
                    "date": data.get("date"),
                    "record_count": record_count,
                    "error_type": type(exc).__name__,
                    "error": error,
                }
            ),
            "actor_id": getattr(user, "pk", None),
            "school_id": getattr(user, "school_id", None),
            "ip_address": get_client_ip(request),
            "method": (getattr(request, "method", "") or "")[:10],
            "path": (getattr(request, "path", "") or "")[:255],
            "status_code": status_code,
            "request_id": (getattr(request, "request_id", "") or "")[:32],
        }
        submit_audit_event(payload)
    except Exception:
        logger.exception("Could not audit an attendance marking error.")
        return

    django_request = unwrap_request(request)
    if django_request is not None:
        django_request._audit_logged = True
