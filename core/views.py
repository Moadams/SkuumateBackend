from rest_framework import generics, status
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import AllowAny
from django.http import JsonResponse
from rest_framework.filters import SearchFilter

from core.filters import AnyFieldFilterBackend
from core.models import AuditLog
from core.permissions import CanAccessAuditLogs
from core.responses import ApiResponse
from core.serializers import AuditLogBulkDeleteSerializer, AuditLogSerializer
from core.services import AuditLogService
from core.utils import log_action
from subscriptions.permissions import HasAuditLogAccess


def server_error(request, template_name=None):
    """Return a JSON 500 that carries the request id for support.

    Django's default 500 page is HTML, which API clients cannot parse. The
    traceback still goes to ``logs/errors.log`` and Sentry; only the opaque
    reference id is exposed to the client.
    """
    request_id = getattr(request, "request_id", None)
    payload = {
        "success": False,
        "message": "An unexpected error occurred. Please try again later.",
        "errors": {"detail": "internal_server_error"},
        "status_code": 500,
    }
    if request_id:
        payload["message"] += f" Reference: {request_id}"
        payload["errors"]["request_id"] = request_id

    response = JsonResponse(payload, status=500)
    if request_id:
        response["X-Request-ID"] = request_id
    return response


class HealthCheckView(APIView):
    """Lightweight health check for container orchestration."""
    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request):
        from django.db import connection
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
        except Exception:
            return Response(
                {"status": "unhealthy", "database": "unreachable"},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        return Response({"status": "healthy"})


class AuditLogListView(generics.ListAPIView):
    """Read-only activity trail.

    Platform superadmins see every school; a school administrator sees only
    their own school (enforced in the queryset, so a foreign id in a filter
    cannot widen it). There is deliberately no create/update route.

    Filtering is plain ORM syntax on these paths and lookups::

        ?action=login
        ?actor__email=ada@example.com
        ?timestamp__date=2026-12-11
        ?timestamp__gte=2026-12-01T00:00:00Z
        ?status_code__gte=400
        ?school__name__icontains=spring
        ?ordering=-timestamp
    """

    permission_classes = [
        CanAccessAuditLogs,
        HasAuditLogAccess,
    ]
    serializer_class = AuditLogSerializer
    filter_backends = [AnyFieldFilterBackend, SearchFilter]
    search_fields = [
        "description",
        "resource",
        "resource_id",
        "actor__email",
        "school__name",
    ]
    filterable_fields = frozenset({
        "id",
        "action",
        "resource",
        "resource_id",
        "description",
        "school",
        "school__name",
        "school__school_code",
        "actor",
        "actor__email",
        "actor__first_name",
        "actor__last_name",
        "method",
        "path",
        "status_code",
        "request_id",
        "ip_address",
        "timestamp",
    })
    filter_aliases = {
        "school_id": "school",
        "actor_id": "actor",
    }

    def get_queryset(self):
        return (
            AuditLogService.scoped_queryset(self.request.user)
            .select_related("actor", "school")
        )


class AuditLogBulkDeleteView(APIView):
    """Delete audit entries by id, date or age. Never updates them."""

    permission_classes = [CanAccessAuditLogs, HasAuditLogAccess]

    def post(self, request, *args, **kwargs):
        serializer = AuditLogBulkDeleteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            deleted = AuditLogService.bulk_delete(
                actor=request.user,
                **serializer.validated_data,
            )
        except ValueError as exc:
            return ApiResponse.error(message=str(exc))

        log_action(
            action=AuditLog.Action.DELETE,
            resource="AuditLog",
            description=f"Deleted {deleted} audit log entries",
            metadata={
                "deleted": deleted,
                "filters": {
                    key: value
                    for key, value in serializer.validated_data.items()
                    if value not in (None, [], False)
                },
            },
            request=request,
        )
        return ApiResponse.success(
            data={"deleted": deleted},
            message=f"{deleted} audit log entries deleted.",
        )


class ClearAuditLogsView(APIView):
    """Delete every audit entry the caller is allowed to see."""

    permission_classes = [CanAccessAuditLogs, HasAuditLogAccess]

    def delete(self, request, *args, **kwargs):
        deleted = AuditLogService.bulk_delete(
            actor=request.user,
            delete_all=True,
        )

        log_action(
            action=AuditLog.Action.DELETE,
            resource="AuditLog",
            description=f"Cleared {deleted} audit log entries",
            metadata={"deleted": deleted, "delete_all": True},
            request=request,
        )
        return ApiResponse.success(
            data={"deleted": deleted},
            message=f"{deleted} audit log entries deleted.",
        )
