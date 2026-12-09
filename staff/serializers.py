from django.contrib.auth.password_validation import validate_password
from django.core import exceptions
from rest_framework import serializers

from core.validations import validate_date, validate_name, validate_phone_number
from staff.enums.staff_status import StaffStatus
from students.utils import generate_user_email

from .models import (
    PERMISSION_CHOICES,
    PERMISSION_KEYS,
    PermissionKey,
    StaffPosition,
    StaffProfile,
)


class PermissionChoiceSerializer(serializers.Serializer):
    """Returns all available permission keys grouped by module."""

    def to_representation(self, instance):
        grouped = {}
        for key, label in PERMISSION_CHOICES:
            module = key.split(".")[0]
            if module not in grouped:
                grouped[module] = []
            grouped[module].append({"key": key, "label": label})
        return grouped


class PermissionKeysField(serializers.ListField):
    """Handles permission keys as a list, backed by the M2M relation."""
    child = serializers.CharField(max_length=100)

    def to_representation(self, value):
        if hasattr(value, "values_list"):
            return sorted(value.values_list("key", flat=True))
        if hasattr(value, "permission_keys"):
            return sorted(value.permission_keys())
        return sorted(set(value or []))

    def to_internal_value(self, data):
        keys = list(set(super().to_internal_value(data)))
        invalid = [k for k in keys if k not in PERMISSION_KEYS]
        if invalid:
            raise serializers.ValidationError(
                f"Invalid permission key(s): {', '.join(sorted(invalid))}. "
                f"Use GET /api/v1/staff/permissions/ to see valid keys."
            )
        return keys


class StaffPositionSerializer(serializers.ModelSerializer):
    permissions = PermissionKeysField(required=False)
    staff_count = serializers.SerializerMethodField()
    permission_labels = serializers.SerializerMethodField()

    class Meta:
        model = StaffPosition
        fields = (
            "id",
            "name",
            "description",
            "permissions",
            "permission_labels",
            "is_system",
            "staff_count",
            "created_at",
            "updated_at",
        )
        read_only_fields = (
            "id", "is_system", "permission_labels", "created_at", "updated_at"
        )

    def get_staff_count(self, obj):
        return obj.staff_members.filter(
            status=StaffStatus.ACTIVE
        ).count()

    def get_permission_labels(self, obj):
        label_map = dict(PERMISSION_CHOICES)
        return [
            {"key": k, "label": label_map.get(k, k)}
            for k in sorted(obj.permission_keys())
        ]

    def create(self, validated_data):
        keys = validated_data.pop("permissions", [])
        position = StaffPosition.objects.create(**validated_data)
        if keys:
            position.permissions.set(
                PermissionKey.objects.filter(key__in=keys)
            )
        return position

    def update(self, instance, validated_data):
        keys = validated_data.pop("permissions", None)
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()
        if keys is not None:
            instance.permissions.set(
                PermissionKey.objects.filter(key__in=keys)
            )
        return instance


class StaffPositionWriteSerializer(StaffPositionSerializer):
    """Used for create/update — validates name uniqueness per school."""

    def validate_name(self, value):
        school = self.context["school"]
        qs = StaffPosition.objects.filter(
            school=school,
            name__iexact=value,
        )
        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError(
                f"A position named '{value}' already exists."
            )
        return value

class StaffListSerializer(serializers.ModelSerializer):
    user_id = serializers.UUIDField(source="user.id", allow_null=True, required=False)
    class Meta:
        model = StaffProfile
        fields = (
            "id",
            "user_id",
            "employee_id",
            "full_name",
            "email",
            "phone",
            "role",
            "profile_photo",
            "status",
            "employment_type"
        )

        read_only_fields = ("id", "user_id")

class StaffProfileSerializer(serializers.ModelSerializer):
    profile_photo_url = serializers.SerializerMethodField()
    positions = StaffPositionSerializer(many=True, read_only=True)

    class Meta:
        model = StaffProfile
        fields = (
            "id",
            "employee_id",
            "first_name",
            "last_name",
            "full_name",
            "email",
            "phone",
            "employment_type",
            "status",
            "date_joined",
            "phone",
            "address",
            "profile_photo_url",
            "role",
            "user",
            "positions",
        )
        read_only_fields = (
            "id", "employee_id", "created_at", "updated_at"
        )

    def get_profile_photo_url(self, obj):
        request = self.context.get("request")
        if obj.profile_photo and request:
            return request.build_absolute_uri(obj.profile_photo.url)
        return None


class StaffCreationSerializer(serializers.ModelSerializer):
    phone = serializers.CharField(required=True)
    def validate_role(self, value):
        if value not in ("admin", "teacher", "finance_manager"):
            raise serializers.ValidationError("Select a school staff role.")
        request = self.context.get("request")
        if value == "admin" and request:
            from core.permissions import effective_keys
            if request.user.role != "admin" and "school.manage" not in effective_keys(request.user):
                raise serializers.ValidationError("Only a school administrator can create administrators.")
        return value

    class Meta:
        model = StaffProfile
        fields = (
            "first_name",
            "last_name",
            "employee_id",
            "date_joined",
            "employment_type",
            "email",
            "phone",
            "address",
            "profile_photo",
            "role"
        )

    def validate(self, attrs):
        if not attrs.get("email"):
            attrs["email"] = generate_user_email(
                attrs.get("first_name", ""),
                attrs.get("last_name", ""),
                domain=self.context["school"].school_email_domain or "skuumate.com"
            )
        return attrs

    def validate_first_name(self, value):
        return validate_name(value, "First name")

    def validate_last_name(self, value):
        return validate_name(value, "Last name")

    def validate_phone(self, value):
        return validate_phone_number(value, "Phone number")

    def validate_date_joined(self, value):
        return validate_date(value, "Date joined")


class UpdateStaffSerializer(serializers.ModelSerializer):

    class Meta:
        model = StaffProfile
        fields = (
            "first_name",
            "last_name",
            "employee_id",
            "date_joined",
            "employment_type",
            "status",
            "email",
            "phone",
            "address",
            "profile_photo",
        )


class ResetPasswordSerializer(serializers.Serializer):
    password = serializers.CharField(write_only = True, required = True)
    confirm_password = serializers.CharField(write_only = True, required = True)

    def validate_password(self, value):
        try:
            validate_password(value)
        except exceptions.ValidationError as e:
            raise serializers.ValidationError(list(e.messages()))
        return value

    def validate(self, data):
        if data.get('password') != data.get('confirm_password'):
            raise serializers.ValidationError({
                "password":"New password and confirm password do not match"
            })
        return data


class PlatformStaffSerializer(serializers.ModelSerializer):
    """Platform-superadmin projection of a staff profile, with school context."""

    school_name = serializers.CharField(source="school.name", read_only=True)
    school_code = serializers.CharField(
        source="school.school_code", read_only=True, allow_null=True
    )
    user_id = serializers.SerializerMethodField()
    user_email = serializers.SerializerMethodField()
    position_names = serializers.SerializerMethodField()
    profile_photo_url = serializers.SerializerMethodField()

    class Meta:
        model = StaffProfile
        fields = (
            "id",
            "employee_id",
            "first_name",
            "last_name",
            "full_name",
            "email",
            "phone",
            "role",
            "status",
            "employment_type",
            "date_joined",
            "address",
            "user_id",
            "user_email",
            "school",
            "school_name",
            "school_code",
            "position_names",
            "profile_photo_url",
            "created_at",
            "updated_at",
        )

    def get_user_id(self, obj):
        return str(obj.user_id) if obj.user_id else None

    def get_user_email(self, obj):
        return obj.user.email if obj.user_id else None

    def get_position_names(self, obj):
        return [position.name for position in obj.positions.all()]

    def get_profile_photo_url(self, obj):
        request = self.context.get("request")
        if obj.profile_photo and request:
            return request.build_absolute_uri(obj.profile_photo.url)
        return None
