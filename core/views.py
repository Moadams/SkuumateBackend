from rest_framework import generics, status
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import AllowAny
from django.http import JsonResponse
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework.filters import SearchFilter, OrderingFilter

from core.permissions import CanAccessAuditLogs
from core.models import AuditLog
from core.serializers import AuditLogSerializer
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
    permission_classes = [
        CanAccessAuditLogs,
        HasAuditLogAccess,
    ]
    serializer_class = AuditLogSerializer
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ["action", "resource"]
    search_fields = ["description", "resource", "actor__email"]
    ordering_fields = ["timestamp", "action", "resource"]
    ordering = ["-timestamp"]

    def get_queryset(self):
        if self.request.user.is_superuser:
            return AuditLog.objects.all()
        return AuditLog.objects.filter(school=self.request.user.school)


class ClearAuditLogsView(APIView):
    permission_classes = [CanAccessAuditLogs, HasAuditLogAccess]

    def delete(self, request, *args, **kwargs):
        if request.user.is_superuser:
            audit_logs = AuditLog.objects.all()
        audit_logs = AuditLog.objects.filter(school=request.user.school)
        audit_logs.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
