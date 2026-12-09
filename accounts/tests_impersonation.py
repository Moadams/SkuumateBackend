import datetime

from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase
from rest_framework_simplejwt.tokens import AccessToken, RefreshToken

from accounts.models import User
from core.models import AuditLog
from schools.models import School
from subscriptions.state import ALWAYS_REACHABLE_URL_NAMES


def create_user(school, email, role, **extra):
    return User.objects.create_user(
        email=email,
        password="password123",
        first_name="Test",
        last_name="User",
        role=role,
        school=school,
        **extra,
    )


class ImpersonationAPITests(APITestCase):
    def setUp(self):
        self.school = School.objects.create(
            name="Impersonation School",
            school_code="IMP",
            email="imp@example.com",
        )
        self.superadmin = create_user(
            None, "root@platform.com", User.Role.SUPERADMIN
        )
        self.admin = create_user(self.school, "admin@imp.com", User.Role.ADMIN)
        self.teacher = create_user(
            self.school, "teacher@imp.com", User.Role.TEACHER
        )

    def _start(self, target=None):
        self.client.force_authenticate(self.superadmin)
        return self.client.post(
            reverse("impersonate-user"),
            {"user_id": str((target or self.admin).id)},
            format="json",
        )

    def _tokens(self, response):
        data = response.data["data"]
        return data["access"], data["refresh"]

    # ── Access control ────────────────────────────────────────────────

    def test_superadmin_can_impersonate_a_school_user(self):
        response = self._start()

        self.assertEqual(response.status_code, 200)
        data = response.data["data"]
        self.assertEqual(data["user"]["id"], str(self.admin.id))

        token = AccessToken(data["access"])
        self.assertEqual(token["user_id"], str(self.admin.id))
        self.assertEqual(token["impersonated_by"], str(self.superadmin.id))
        self.assertTrue(token["impersonation_session"])

        self.assertEqual(
            data["impersonation"]["actor"]["id"], str(self.superadmin.id)
        )

    def test_school_admin_cannot_impersonate(self):
        self.client.force_authenticate(self.admin)

        response = self.client.post(
            reverse("impersonate-user"),
            {"user_id": str(self.teacher.id)},
            format="json",
        )

        self.assertEqual(response.status_code, 403)
        self.assertFalse(
            AuditLog.objects.filter(action=AuditLog.Action.IMPERSONATE).exists()
        )

    def test_anonymous_cannot_impersonate(self):
        response = self.client.post(
            reverse("impersonate-user"),
            {"user_id": str(self.admin.id)},
            format="json",
        )

        self.assertEqual(response.status_code, 401)

    def test_platform_accounts_are_not_impersonatable(self):
        other_superadmin = create_user(
            None, "other@platform.com", User.Role.SUPERADMIN
        )

        response = self._start(target=other_superadmin)

        self.assertEqual(response.status_code, 404)

    def test_inactive_and_deleted_users_are_not_impersonatable(self):
        inactive = create_user(self.school, "inactive@imp.com", User.Role.STAFF)
        inactive.is_active = False
        inactive.save(update_fields=["is_active"])
        deleted = create_user(self.school, "deleted@imp.com", User.Role.STAFF)
        deleted.deleted_at = timezone.now()
        deleted.save(update_fields=["deleted_at"])

        self.assertEqual(self._start(target=inactive).status_code, 404)
        self.assertEqual(self._start(target=deleted).status_code, 404)

    def test_impersonated_access_token_acts_as_the_target(self):
        access, _ = self._tokens(self._start())

        self.client.force_authenticate(None)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {access}")
        response = self.client.get(reverse("me"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["data"]["id"], str(self.admin.id))

    # ── Audit trail ───────────────────────────────────────────────────

    def test_every_impersonation_is_logged_at_platform_level(self):
        access, refresh = self._tokens(self._start())

        log = AuditLog.objects.get(action=AuditLog.Action.IMPERSONATE)
        self.assertEqual(log.actor, self.superadmin)
        self.assertIsNone(log.school_id)
        self.assertEqual(log.resource_id, str(self.admin.id))
        self.assertEqual(log.metadata["phase"], "start")
        self.assertEqual(
            log.metadata["session_id"], AccessToken(access)["impersonation_session"]
        )

        # Nothing lands in the target school's audit log.
        self.assertFalse(AuditLog.objects.filter(school=self.school).exists())

        self.client.force_authenticate(None)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {access}")
        self.client.post(
            reverse("end-impersonation"), {"refresh": refresh}, format="json"
        )

        end_log = [
            entry
            for entry in AuditLog.objects.filter(
                action=AuditLog.Action.IMPERSONATE
            )
            if entry.metadata.get("phase") == "end"
        ][0]
        self.assertEqual(end_log.actor, self.superadmin)
        self.assertIsNone(end_log.school_id)
        self.assertEqual(end_log.metadata["phase"], "end")

    def test_target_last_login_is_not_touched(self):
        self._start()

        self.admin.refresh_from_db()
        self.assertIsNone(self.admin.last_login)

    # ── Ending a session ──────────────────────────────────────────────

    def test_impersonated_user_can_end_the_session(self):
        access, refresh = self._tokens(self._start())

        self.client.force_authenticate(None)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {access}")
        response = self.client.post(
            reverse("end-impersonation"), {"refresh": refresh}, format="json"
        )

        self.assertEqual(response.status_code, 200)

        # The refresh token no longer works.
        self.client.credentials()
        refreshed = self.client.post(
            reverse("token-refresh"), {"refresh": refresh}, format="json"
        )
        self.assertEqual(refreshed.status_code, 401)

    def test_superadmin_can_end_after_restoring_their_session(self):
        _, refresh = self._tokens(self._start())
        admin_access = str(
            RefreshToken.for_user(self.superadmin).access_token
        )

        self.client.force_authenticate(None)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {admin_access}")
        response = self.client.post(
            reverse("end-impersonation"), {"refresh": refresh}, format="json"
        )

        self.assertEqual(response.status_code, 200)
        end_log = [
            entry
            for entry in AuditLog.objects.filter(
                action=AuditLog.Action.IMPERSONATE
            )
            if entry.metadata.get("phase") == "end"
        ][0]
        self.assertEqual(end_log.actor, self.superadmin)

    def test_another_school_user_cannot_end_the_session(self):
        _, refresh = self._tokens(self._start())

        self.client.force_authenticate(self.teacher)
        response = self.client.post(
            reverse("end-impersonation"), {"refresh": refresh}, format="json"
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(
            any(
                entry.metadata.get("phase") == "end"
                for entry in AuditLog.objects.filter(
                    action=AuditLog.Action.IMPERSONATE
                )
            )
        )

    def test_ending_an_already_ended_session_is_idempotent(self):
        access, refresh = self._tokens(self._start())
        self.client.force_authenticate(None)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {access}")
        self.client.post(
            reverse("end-impersonation"), {"refresh": refresh}, format="json"
        )

        response = self.client.post(
            reverse("end-impersonation"), {"refresh": refresh}, format="json"
        )

        self.assertEqual(response.status_code, 200)

    # ── Token lifetimes survive refresh ───────────────────────────────

    def test_refresh_keeps_impersonation_lifetimes_and_claims(self):
        _, refresh = self._tokens(self._start())

        self.client.force_authenticate(None)
        self.client.credentials()
        response = self.client.post(
            reverse("token-refresh"), {"refresh": refresh}, format="json"
        )

        self.assertEqual(response.status_code, 200)
        now = timezone.now().timestamp()
        access = AccessToken(response.data["access"])
        rotated = RefreshToken(response.data["refresh"])

        self.assertLessEqual(
            access["exp"] - now,
            datetime.timedelta(minutes=30).total_seconds() + 60,
        )
        self.assertLessEqual(
            rotated["exp"] - now,
            datetime.timedelta(hours=2).total_seconds() + 60,
        )
        self.assertEqual(rotated["impersonated_by"], str(self.superadmin.id))

    def test_impersonation_urls_survive_a_locked_subscription(self):
        self.assertIn("impersonate-user", ALWAYS_REACHABLE_URL_NAMES)
        self.assertIn("end-impersonation", ALWAYS_REACHABLE_URL_NAMES)
