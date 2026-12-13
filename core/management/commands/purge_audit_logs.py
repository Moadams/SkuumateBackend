"""Delete audit log entries past the retention window.

Run daily from the host's scheduler (there is no Celery beat in this repo)::

    APP_ENV=production python manage.py purge_audit_logs
    APP_ENV=production python manage.py purge_audit_logs --days 30 --dry-run

The window defaults to ``settings.AUDIT_LOG_RETENTION_DAYS`` (90 days).
"""
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from core.services import AuditLogService


class Command(BaseCommand):
    help = "Delete audit log entries older than the retention window."

    def add_arguments(self, parser):
        parser.add_argument(
            "--days",
            type=int,
            default=None,
            help="Retention window in days (default: AUDIT_LOG_RETENTION_DAYS).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report how many rows would be deleted without deleting.",
        )

    def handle(self, *args, **options):
        days = options["days"]
        if days is None:
            days = getattr(settings, "AUDIT_LOG_RETENTION_DAYS", 90)

        try:
            count = AuditLogService.purge_older_than(
                days,
                dry_run=options["dry_run"],
            )
        except ValueError as exc:
            raise CommandError(str(exc)) from exc

        if options["dry_run"]:
            self.stdout.write(
                f"{count} audit log entries older than {days} days would be deleted."
            )
        else:
            self.stdout.write(
                self.style.SUCCESS(
                    f"Deleted {count} audit log entries older than {days} days."
                )
            )
