from rest_framework import serializers
from .models import AuditLog


class AuditLogSerializer(serializers.ModelSerializer):
    action_display = serializers.CharField(source="get_action_display", read_only=True)
    actor_id = serializers.UUIDField(read_only=True, allow_null=True)
    actor_name = serializers.CharField(source="actor.full_name", read_only=True)
    actor_email = serializers.CharField(source="actor.email", read_only=True)
    school_id = serializers.UUIDField(read_only=True, allow_null=True)
    school_name = serializers.CharField(source="school.name", read_only=True)

    class Meta:
        model = AuditLog
        fields = [
            "id",
            "action",
            "action_display",
            "resource",
            "resource_id",
            "school_id",
            "school_name",
            "actor_id",
            "actor_name",
            "actor_email",
            "description",
            "metadata",
            "method",
            "path",
            "status_code",
            "request_id",
            "duration_ms",
            "ip_address",
            "timestamp",
        ]
        read_only_fields = fields


class AuditLogBulkDeleteSerializer(serializers.Serializer):
    """Exactly one deletion filter must be supplied."""

    ids = serializers.ListField(
        child=serializers.UUIDField(),
        required=False,
        allow_empty=False,
    )
    before = serializers.DateField(required=False)
    older_than_days = serializers.IntegerField(required=False, min_value=1)
    delete_all = serializers.BooleanField(required=False, default=False)

    FILTERS = ("ids", "before", "older_than_days")

    def validate(self, attrs):
        provided = [name for name in self.FILTERS if attrs.get(name)]
        delete_all = attrs.get("delete_all")
        if not provided and not delete_all:
            raise serializers.ValidationError(
                "Provide ids, before, older_than_days, or delete_all."
            )
        if len(provided) > 1:
            raise serializers.ValidationError(
                "Use only one of ids, before, or older_than_days."
            )
        if delete_all and provided:
            raise serializers.ValidationError(
                "delete_all cannot be combined with another filter."
            )
        return attrs