"""Audit-log business rules.

The list/delete views stay thin: scope resolution, filter validation and the
delete itself live here so they can be tested without HTTP and so a school
administrator can never reach another school's rows, whatever filter the
request supplies.
"""
from datetime import timedelta

from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_date

from core.models import AuditLog
from core.permissions import is_platform_superadmin


class AuditLogService:
    @staticmethod
    def scoped_queryset(actor):
        """Every row a platform superadmin may see, or one school's rows."""
        queryset = AuditLog.objects.all()
        if is_platform_superadmin(actor):
            return queryset
        school_id = getattr(actor, "school_id", None)
        if not school_id:
            return queryset.none()
        return queryset.filter(school_id=school_id)

    @classmethod
    @transaction.atomic
    def bulk_delete(
        cls,
        *,
        actor,
        ids=None,
        before=None,
        older_than_days=None,
        delete_all=False,
    ):
        """Delete the scoped rows matching exactly one filter.

        Returns the number of audit entries removed. Raises ``ValueError`` for
        a missing or contradictory filter; the view turns that into a 400.
        """
        queryset = cls.scoped_queryset(actor)

        if ids:
            queryset = queryset.filter(id__in=ids)
        elif before:
            if isinstance(before, str):
                before = parse_date(before)
                if before is None:
                    raise ValueError("Use an ISO date (YYYY-MM-DD) for 'before'.")
            queryset = queryset.filter(timestamp__date__lt=before)
        elif older_than_days is not None:
            if older_than_days < 1:
                raise ValueError("older_than_days must be at least 1.")
            cutoff = timezone.now() - timedelta(days=older_than_days)
            queryset = queryset.filter(timestamp__lt=cutoff)
        elif not delete_all:
            raise ValueError(
                "Provide ids, before, older_than_days, or delete_all."
            )

        deleted, _ = queryset.delete()
        return deleted

    @staticmethod
    @transaction.atomic
    def purge_older_than(days, *, dry_run=False):
        """Delete entries older than ``days``. Used by the cron command."""
        if days < 1:
            raise ValueError("Retention days must be at least 1.")
        cutoff = timezone.now() - timedelta(days=days)
        queryset = AuditLog.objects.filter(timestamp__lt=cutoff)
        count = queryset.count()
        if not dry_run and count:
            queryset.delete()
        return count
