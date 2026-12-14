import datetime
import decimal
import ipaddress
import uuid

from django.core.files.uploadedfile import UploadedFile
from rest_framework.settings import api_settings

from .logging import unwrap_request
from .models import AuditLog

REDACTED = "[REDACTED]"

# Metadata keys whose values must never reach the audit log.
SENSITIVE_KEY_PARTS = (
    "password",
    "token",
    "secret",
    "api_key",
    "api-key",
    "apikey",
    "authorization",
    "credential",
)


def is_sensitive_key(key):
    lowered = str(key).lower()
    return any(part in lowered for part in SENSITIVE_KEY_PARTS)


def sanitize_audit_payload(data):
    """Return ``data`` as JSON-safe audit metadata, redacting secret-like keys.

    Uploaded files are replaced with metadata. Used by both
    ``AuditLogMixin`` and the free-standing ``log_action`` helper so every
    audit path redacts alike.
    """
    if isinstance(data, dict):
        return {
            key: (REDACTED if is_sensitive_key(key) else sanitize_audit_payload(value))
            for key, value in data.items()
            if not isinstance(value, UploadedFile)
        }
    if isinstance(data, (list, tuple)):
        return [
            sanitize_audit_payload(item)
            for item in data
            if not isinstance(item, UploadedFile)
        ]
    if isinstance(data, UploadedFile):
        return {
            "filename": getattr(data, "name", None),
            "size": getattr(data, "size", None),
            "content_type": getattr(data, "content_type", None),
        }
    # A JSONField cannot store these types, and audit metadata is assembled
    # from validated serializer data, which contains UUIDs and dates.
    if isinstance(data, uuid.UUID):
        return str(data)
    if isinstance(data, (datetime.datetime, datetime.date)):
        return data.isoformat()
    if isinstance(data, decimal.Decimal):
        return str(data)
    return data


def log_action(
    action,
    resource,
    resource_id="",
    description="",
    actor=None,
    school=None,
    metadata=None,
    request=None,
    inherit_school=True,
):
    """
    Helper to create an audit log entry from anywhere in the codebase.

    Usage:
        log_action(
            action=AuditLog.Action.CREATE,
            resource="Student",
            resource_id=str(student.id),
            description=f"Student {student.full_name} enrolled",
            actor=request.user,
            school=request.user.school,
            request=request,
        )

    ``inherit_school=False`` keeps the entry platform-level (``school=None``)
    even when the request is authenticated as a school user. Impersonation
    logging uses this so school admins cannot see platform activity.
    """
    ip = None
    method = ""
    path = ""
    request_id = ""
    if request:
        ip = get_client_ip(request)
        if actor is None:
            actor = resolve_actor(request, actor)
        if inherit_school and school is None and hasattr(request.user, "school"):
            school = request.user.school
        method = getattr(request, "method", "") or ""
        path = (getattr(request, "path", "") or "")[:255]
        request_id = getattr(request, "request_id", "") or ""

    AuditLog.objects.create(
        action=action,
        resource=resource,
        resource_id=str(resource_id),
        description=description,
        actor=actor,
        school=school,
        metadata=sanitize_audit_payload(metadata) if metadata else {},
        ip_address=ip,
        method=method,
        path=path,
        request_id=request_id,
    )

    # A structured entry already describes this request. Tell the generic
    # AuditLogMiddleware not to add a second, less useful row for it.
    if request is not None:
        django_request = unwrap_request(request)
        if django_request is not None:
            django_request._audit_logged = True


def resolve_actor(request, actor):
    if actor is not None:
        return actor
    
    if request and hasattr(request, "user"):
        return request.user if request.user.is_authenticated else None
    
    return None

def get_client_ip(request):
    """Return a validated client address, honouring ``NUM_PROXIES``.

    Mirrors DRF's throttle identity so the audit trail and the login throttle
    agree on who the client is. An unparsable or spoofed value yields ``None``
    rather than a ``GenericIPAddressField`` error on the audit insert.
    """
    forwarded_for = request.META.get("HTTP_X_FORWARDED_FOR")
    remote_addr = request.META.get("REMOTE_ADDR")
    num_proxies = api_settings.NUM_PROXIES

    if forwarded_for:
        addresses = [part.strip() for part in forwarded_for.split(",") if part.strip()]
        if num_proxies is None:
            candidate = "".join(forwarded_for.split())
        elif num_proxies == 0 or not addresses:
            candidate = remote_addr
        else:
            candidate = addresses[-min(num_proxies, len(addresses))]
    else:
        candidate = remote_addr

    try:
        return str(ipaddress.ip_address(candidate))
    except (TypeError, ValueError):
        return None