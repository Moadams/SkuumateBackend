"""Create and manage per-user in-app notifications.

This is the only place that should create ``InAppNotification`` rows so
delivery rules (dedupe/targeting defaults) stay consistent.
"""
from __future__ import annotations

from django.utils import timezone

from communications.models import InAppNotification


class InAppNotificationService:
    @staticmethod
    def _is_enabled(*, recipient, category):
        from communications.models import NotificationPreference

        pref = (
            NotificationPreference.objects.filter(user=recipient, category=category)
            .only("in_app_enabled")
            .first()
        )
        return True if pref is None else bool(pref.in_app_enabled)

    @classmethod
    def get_preferences(cls, *, user):
        from communications.models import NotificationPreference

        existing = {
            p.category: p.in_app_enabled
            for p in NotificationPreference.objects.filter(user=user)
        }
        return [
            {
                "category": value,
                "label": label,
                "in_app_enabled": existing.get(value, True),
            }
            for value, label in InAppNotification.Category.choices
        ]

    @classmethod
    def set_preference(cls, *, user, category, in_app_enabled):
        from communications.models import NotificationPreference

        valid = {c for c, _ in InAppNotification.Category.choices}
        if category not in valid:
            raise ValueError("Unknown notification category.")
        pref, _ = NotificationPreference.objects.update_or_create(
            user=user,
            category=category,
            defaults={"in_app_enabled": bool(in_app_enabled)},
        )
        return pref

    @staticmethod
    def notify_user(
        *,
        recipient,
        title,
        body="",
        category=InAppNotification.Category.GENERAL,
        school=None,
        actor=None,
        action_url="",
        action_label="",
        metadata=None,
    ):
        """Create one inbox notification for a user.

        ``school`` defaults to the recipient's school when omitted. Pass
        ``school=None`` explicitly only for true platform-wide notices.
        Returns ``None`` when the recipient has disabled the category.
        """
        if recipient is None or not getattr(recipient, "is_authenticated", True):
            raise ValueError("A recipient user is required.")

        resolved_school = school if school is not None else getattr(recipient, "school", None)
        if not InAppNotificationService._is_enabled(recipient=recipient, category=category):
            return None
        return InAppNotification.objects.create(
            school=resolved_school,
            recipient=recipient,
            actor=actor,
            category=category,
            title=(title or "").strip(),
            body=body or "",
            action_url=(action_url or "").strip(),
            action_label=(action_label or "").strip(),
            metadata=metadata or {},
        )

    @classmethod
    def notify_users(cls, *, recipients, **kwargs):
        """Create the same notification for multiple users.

        Returns the created ``InAppNotification`` rows. Duplicate recipient
        objects are ignored to avoid accidental double delivery.
        """
        created = []
        seen = set()
        for recipient in recipients:
            recipient_id = getattr(recipient, "id", None)
            if recipient_id is None or recipient_id in seen:
                continue
            seen.add(recipient_id)
            row = cls.notify_user(recipient=recipient, **kwargs)
            if row is not None:
                created.append(row)
        return created

    @staticmethod
    def mark_read(*, notification, user):
        if notification.recipient_id != user.id:
            raise PermissionError("You may not modify this notification.")
        if notification.is_read:
            return notification
        notification.is_read = True
        notification.read_at = timezone.now()
        notification.save(update_fields=["is_read", "read_at", "updated_at"])
        return notification

    @staticmethod
    def mark_unread(*, notification, user):
        if notification.recipient_id != user.id:
            raise PermissionError("You may not modify this notification.")
        if not notification.is_read:
            return notification
        notification.is_read = False
        notification.read_at = None
        notification.save(update_fields=["is_read", "read_at", "updated_at"])
        return notification

    @staticmethod
    def mark_all_read(*, user):
        now = timezone.now()
        return InAppNotification.objects.filter(
            recipient=user, is_read=False
        ).update(is_read=True, read_at=now, updated_at=now)

    @classmethod
    def notify_audience_members(
        cls,
        *,
        school,
        audience,
        title,
        body="",
        category=InAppNotification.Category.ANNOUNCEMENT,
        actor=None,
        action_url="",
        action_label="",
        metadata=None,
    ):
        """Create in-app inbox rows for audience members that map to users.

        `audience` items are `broadcast.AudienceMember` instances. Only
        members with a resolvable active `accounts.User` receive an in-app
        row; email/SMS-only contacts are ignored.
        """
        from accounts.models import User
        from guardian.models import Guardian
        from staff.models import StaffProfile

        guardian_ids = []
        staff_ids = []
        user_ids = []
        for member in audience:
            if member.recipient_type == "guardian":
                guardian_ids.append(member.recipient_id)
            elif member.recipient_type == "staff":
                staff_ids.append(member.recipient_id)
            elif member.recipient_type == "user":
                user_ids.append(member.recipient_id)

        recipients = []
        seen = set()

        if guardian_ids:
            for guardian in (
                Guardian.objects.filter(pk__in=guardian_ids, school=school)
                .select_related("user_account")
            ):
                user = guardian.user_account
                if user and user.is_active and user.id not in seen:
                    seen.add(user.id)
                    recipients.append(user)

        if staff_ids:
            for profile in (
                StaffProfile.objects.filter(pk__in=staff_ids, school=school)
                .select_related("user")
            ):
                user = profile.user
                if user and user.is_active and user.id not in seen:
                    seen.add(user.id)
                    recipients.append(user)

        if user_ids:
            for user in User.objects.filter(pk__in=user_ids, is_active=True):
                if user.id not in seen:
                    seen.add(user.id)
                    recipients.append(user)

        return cls.notify_users(
            recipients=recipients,
            school=school,
            actor=actor,
            category=category,
            title=title,
            body=body,
            action_url=action_url,
            action_label=action_label,
            metadata=metadata or {},
        )

    @classmethod
    def notify_report_published(cls, *, reports):
        # Notify guardian/student user accounts that a report was published.
        from guardian.models import GuardianStudent

        reports = list(reports)
        if not reports:
            return []

        student_ids = [r.student_id for r in reports]
        links = (
            GuardianStudent.objects.filter(student_id__in=student_ids)
            .select_related("guardian__user_account", "student__user_account", "student")
        )
        guardians_by_student = {}
        for link in links:
            guardians_by_student.setdefault(link.student_id, []).append(link.guardian)

        notifications = []
        seen = set()
        for report in reports:
            term_name = ""
            try:
                term_name = report.term.get_name_display()
            except Exception:
                term_name = str(getattr(report, "term_id", ""))
            student = report.student
            student_name = getattr(student, "full_name", "Student")
            title = "Report card published"
            body = f"{term_name} report for {student_name} is ready.".strip()
            metadata = {
                "source": "report_published",
                "report_id": str(report.id),
                "student_id": str(report.student_id),
                "term_id": str(report.term_id),
            }
            action_url = f"/reports/{report.id}"

            student_user = getattr(student, "user_account", None)
            if student_user and getattr(student_user, "is_active", False):
                key = (student_user.id, str(report.id), "student")
                if key not in seen:
                    seen.add(key)
                    exists = InAppNotification.objects.filter(
                        recipient=student_user,
                        metadata__source="report_published",
                        metadata__report_id=str(report.id),
                        metadata__audience="student",
                    ).exists()
                    if not exists:
                        row = cls.notify_user(
                            recipient=student_user,
                            school=report.school,
                            actor=None,
                            category=InAppNotification.Category.REPORT,
                            title=title,
                            body=body,
                            action_url=action_url,
                            action_label="View report",
                            metadata={**metadata, "audience": "student"},
                        )
                        if row:
                            notifications.append(row)

            for guardian in guardians_by_student.get(report.student_id, []):
                user = getattr(guardian, "user_account", None)
                if not user or not getattr(user, "is_active", False):
                    continue
                key = (user.id, str(report.id), "guardian")
                if key in seen:
                    continue
                seen.add(key)
                exists = InAppNotification.objects.filter(
                    recipient=user,
                    metadata__source="report_published",
                    metadata__report_id=str(report.id),
                    metadata__audience="guardian",
                ).exists()
                if not exists:
                    row = cls.notify_user(
                        recipient=user,
                        school=report.school,
                        actor=None,
                        category=InAppNotification.Category.REPORT,
                        title=title,
                        body=body,
                        action_url=action_url,
                        action_label="View report",
                        metadata={**metadata, "audience": "guardian", "guardian_id": str(guardian.id)},
                    )
                    if row:
                        notifications.append(row)
        return notifications

    @classmethod
    def _student_recipients(cls, *, school, student):
        # Student account + linked guardian accounts (active only).
        from guardian.models import GuardianStudent

        recipients = []
        seen = set()
        student_user = getattr(student, "user_account", None)
        if student_user and getattr(student_user, "is_active", False):
            seen.add(student_user.id)
            recipients.append(("student", student_user, None))

        links = (
            GuardianStudent.objects.filter(student_id=student.id, school=school)
            .select_related("guardian__user_account")
        )
        for link in links:
            user = getattr(link.guardian, "user_account", None)
            if user and getattr(user, "is_active", False) and user.id not in seen:
                seen.add(user.id)
                recipients.append(("guardian", user, str(link.guardian_id)))
        return recipients

    @classmethod
    def notify_student_and_guardians(cls, *, school, student, title, body="", category=InAppNotification.Category.GENERAL, actor=None, action_url="", action_label="", metadata=None, dedupe_key=None):
        """Notify a student's user account and guardian user accounts.

        If ``dedupe_key`` is provided, it is stored in metadata as
        ``dedupe_key`` and used to avoid duplicate rows per recipient.
        """
        notifications = []
        base_meta = dict(metadata or {})
        if dedupe_key:
            base_meta["dedupe_key"] = str(dedupe_key)
        for audience, user, guardian_id in cls._student_recipients(school=school, student=student):
            meta = {**base_meta, "audience": audience, "student_id": str(student.id)}
            if guardian_id:
                meta["guardian_id"] = guardian_id
            if dedupe_key:
                exists = InAppNotification.objects.filter(
                    recipient=user,
                    metadata__dedupe_key=str(dedupe_key),
                    metadata__audience=audience,
                ).exists()
                if exists:
                    continue
            row = cls.notify_user(
                recipient=user,
                school=school,
                actor=actor,
                category=category,
                title=title,
                body=body,
                action_url=action_url,
                action_label=action_label,
                metadata=meta,
            )
            if row:
                notifications.append(row)
        return notifications
