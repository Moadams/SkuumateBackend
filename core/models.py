import uuid
from django.conf import settings
from django.db import models


class TimestampedModel(models.Model):
    """
    Abstract base model that provides:
    - UUID primary key
    - created_at / updated_at timestamps
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    # Declared for static type checkers: Django injects this manager via its
    # metaclass, so tools like Pylance otherwise report it as unknown.
    objects: models.Manager

    class Meta:
        abstract = True
        ordering = ("-created_at",)


class AuditLog(models.Model):

    class Action(models.TextChoices):
        CREATE = "create", "Create"
        UPDATE = "update", "Update"
        DELETE = "delete", "Delete"
        LOGIN = "login", "Login"
        LOGIN_FAILED = "login_failed", "Login failed"
        LOGOUT = "logout", "Logout"
        PASSWORD_RESET = "password_reset", "Password reset"
        IMPERSONATE = "impersonate", "Impersonate"
        ERROR = "error", "Error"
        OTHER = "other", "Other"

    # Declared for static type checkers; Django injects the real manager.
    objects: models.Manager

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    school = models.ForeignKey(
        "schools.School",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="audit_logs",
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="audit_logs",
    )
    action = models.CharField(max_length=20, choices=Action.choices)
    resource = models.CharField(max_length=100)        # e.g. "Student", "Invoice"
    resource_id = models.CharField(max_length=100, blank=True)  # the PK of affected object
    description = models.TextField(blank=True)         # human-readable summary
    metadata = models.JSONField(default=dict, blank=True)  # optional extra data
    ip_address = models.GenericIPAddressField(null=True, blank=True)

    # Request context. Business-rule entries written through ``log_action``
    # and generic entries written by ``AuditLogMiddleware`` share these fields
    # so the list view can filter on one shape.
    method = models.CharField(max_length=10, blank=True)
    path = models.CharField(max_length=255, blank=True)
    status_code = models.PositiveSmallIntegerField(null=True, blank=True)
    request_id = models.CharField(max_length=32, blank=True, db_index=True)
    duration_ms = models.FloatField(null=True, blank=True)

    timestamp = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-timestamp",)
        indexes = (
            models.Index(
                fields=("school", "-timestamp"),
                name="core_audit_school_time_idx",
            ),
            models.Index(
                fields=("action", "-timestamp"),
                name="core_audit_action_time_idx",
            ),
        )

    def __str__(self):
        return f"[{self.action}] {self.resource} by {self.actor} at {self.timestamp}"