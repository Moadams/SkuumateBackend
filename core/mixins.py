from core.responses import ApiResponse
from django.db import transaction
from .utils import log_action, sanitize_audit_payload
from .models import AuditLog


def _make_json_serializable(data):
    """Backwards-compatible alias for :func:`sanitize_audit_payload`."""
    return sanitize_audit_payload(data)


def _audit_description(instance, action_name, resource_name, extra_fields=None):
    """
    Build a detailed audit description from an instance.

    Parameters:
        instance: the model instance that was changed
        action_name: "Create", "Update", or "Delete"
        resource_name: human-readable resource name (e.g. "Student Report")
        extra_fields: dict of additional fields to include in the description
    """
    if instance is None:
        return f"{action_name} {resource_name}"

    # Get the model's verbose name and instance str representation
    model_name = instance.__class__.__name__
    instance_str = str(instance)

    # Build base description
    description = f"{action_name} {resource_name}"

    # Try to add meaningful detail from the instance
    # For models with a 'name' or 'title' field, include it
    for field in ["name", "title", "code", "description"]:
        if hasattr(instance, field):
            value = getattr(instance, field, None)
            if value:
                description = f"{description} — {field.title()}: {value}"
                break

    # Add extra fields if provided
    if extra_fields:
        parts = []
        for key, val in extra_fields.items():
            if val not in (None, "", []):
                parts.append(f"{key}: {val}")
        if parts:
            description = f"{description} ({', '.join(parts)})"

    return description


class AuditLogMixin:
    """
    Mixin for APIView and GenericAPIView subclasses.
    Override audit_* properties per view to control log content.
    """
    audit_action = AuditLog.Action.OTHER
    audit_resource = ""

    def get_audit_metadata(self, instance=None):
        return {
            "instance": str(instance) if instance else None,
            "user": f"{self.request.user.first_name} {self.request.user.last_name}" if self.request.user.is_authenticated else None,
            "data": _make_json_serializable(self.request.data),
        }

    def get_audit_description(self, instance):
        return _audit_description(
            instance,
            self.audit_action.capitalize(),
            self.audit_resource or self.__class__.__name__.replace("View", "").replace("APIView", "").lower(),
        )

    def perform_create(self, serializer, **kwargs):
        # Resolve the tenant FK *before* opening the transaction.
        # On SQLite a transaction that reads first and writes second cannot
        # upgrade its shared lock to a write lock: the upgrade fails with
        # "database is locked" immediately (the busy timeout is never used),
        # so a concurrent writer turns this request into a 500. Resolving the
        # school here keeps the INSERT the first statement in the transaction.
        school = self.request.user.school
        if school:
            kwargs["school"] = school
        with transaction.atomic():
            instance = serializer.save(**kwargs)
            log_action(
                action=AuditLog.Action.CREATE,
                resource=self.audit_resource,
                resource_id=str(instance.pk),
                description=self.get_audit_description(instance),
                request=self.request,
                metadata=self.get_audit_metadata(instance),
            )
        return instance

    @transaction.atomic
    def perform_update(self, serializer):
        instance = serializer.save()
        log_action(
            action=AuditLog.Action.UPDATE,
            resource=self.audit_resource,
            resource_id=str(instance.pk),
            description=self.get_audit_description(instance),
            request=self.request,
            metadata=self.get_audit_metadata(instance),
        )
        return instance

    @transaction.atomic
    def perform_destroy(self, instance):
        log_action(
            action=AuditLog.Action.DELETE,
            resource=self.audit_resource,
            resource_id=str(instance.pk),
            description=self.get_audit_description(instance),
            request=self.request,
            metadata=self.get_audit_metadata(instance),
        )
        instance.delete()


class OptionalPaginationMixin:
    """List views that paginate by default but can return every row.

    ``GET ...?paginate=false`` (also ``0``, ``no``, ``off``) disables
    pagination for that request; anything else uses the view's
    ``pagination_class`` (``StandardPagination`` by default). Drop this on
    any ``generics.ListAPIView`` and its ``list()`` returns the usual
    ``ApiResponse`` envelope with a bare list in the unpaginated branch,
    matching the rest of the project's list endpoints.
    """

    pagination_param = "paginate"
    unpaginated_values = frozenset({"false", "0", "no", "off"})

    def pagination_disabled(self):
        raw_value = self.request.query_params.get(self.pagination_param)
        return (
            raw_value is not None
            and raw_value.strip().lower() in self.unpaginated_values
        )

    def paginate_queryset(self, queryset):
        if self.pagination_disabled():
            return None
        return super().paginate_queryset(queryset)

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)
        if page is not None:
            serializer = self.get_serializer(page, many=True)
            return self.get_paginated_response(serializer.data)
        serializer = self.get_serializer(queryset, many=True)
        return ApiResponse.success(data=serializer.data)


class ExportMixin:
    """
    Adds an /export/ action to any ListAPIView or ViewSet.
    Returns the full unpaginated queryset using the same
    filters and serializer as the list endpoint.
    """
    export_serializer_class = None  # override if export needs a different serializer

    def get_export_serializer_class(self):
        return self.export_serializer_class or self.serializer_class

    def export(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        serializer_class = self.get_export_serializer_class()
        serializer = serializer_class(queryset, many=True)
        return ApiResponse.success(
            data={
                "count": queryset.count(),
                "results": serializer.data,
            },
            message="Export data retrieved successfully.",
        )
