from django.contrib.auth.tokens import default_token_generator
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from rest_framework.test import APITestCase

from accounts.models import User
from core.models import AuditLog
from schools.models import School

LOGIN_URL = "/api/v1/auth/login/"
FORGOT_URL = "/api/v1/auth/forgot-password/"
RESET_URL = "/api/v1/auth/reset-password/"


class AuthAuditTests(APITestCase):
    def setUp(self):
        self.school = School.objects.create(
            name="Audit School",
            school_code="AUD",
            email="audit-school@example.com",
        )
        self.user = User.objects.create_user(
            email="user@example.com",
            password="correct-password",
            first_name="Test",
            last_name="User",
            role=User.Role.ADMIN,
            school=self.school,
        )

    def test_successful_login_is_logged(self):
        response = self.client.post(
            LOGIN_URL,
            {"email": self.user.email, "password": "correct-password"},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        entry = AuditLog.objects.get()
        self.assertEqual(entry.action, AuditLog.Action.LOGIN)
        self.assertEqual(entry.actor, self.user)
        self.assertEqual(entry.school, self.school)
        self.assertEqual(entry.resource_id, str(self.user.id))
        self.assertNotIn("password", entry.metadata)

    def test_failed_login_is_logged_without_the_password(self):
        response = self.client.post(
            LOGIN_URL,
            {"email": self.user.email, "password": "wrong-password"},
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        entry = AuditLog.objects.get()
        self.assertEqual(entry.action, AuditLog.Action.LOGIN_FAILED)
        self.assertIsNone(entry.actor)
        self.assertEqual(entry.school, self.school)
        self.assertEqual(entry.metadata["email"], self.user.email)
        self.assertNotIn("wrong-password", str(entry.metadata))
        self.assertNotIn("wrong-password", entry.description)

    def test_failed_login_for_unknown_email_stays_platform_level(self):
        response = self.client.post(
            LOGIN_URL,
            {"email": "nobody@example.com", "password": "wrong-password"},
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        entry = AuditLog.objects.get()
        self.assertEqual(entry.action, AuditLog.Action.LOGIN_FAILED)
        self.assertIsNone(entry.school)
        self.assertFalse(entry.metadata["user_exists"])

    def test_forgot_password_request_is_logged_for_the_school(self):
        response = self.client.post(
            FORGOT_URL,
            {"email": self.user.email},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        entry = AuditLog.objects.get()
        self.assertEqual(entry.action, AuditLog.Action.PASSWORD_RESET)
        self.assertEqual(entry.school, self.school)
        self.assertEqual(entry.metadata["phase"], "request")
        self.assertTrue(entry.metadata["user_exists"])

    def test_forgot_password_for_unknown_email_is_still_logged(self):
        response = self.client.post(
            FORGOT_URL,
            {"email": "nobody@example.com"},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        entry = AuditLog.objects.get()
        self.assertEqual(entry.action, AuditLog.Action.PASSWORD_RESET)
        self.assertIsNone(entry.school)
        self.assertFalse(entry.metadata["user_exists"])

    def _reset_payload(self, token=None):
        return {
            "uid": urlsafe_base64_encode(force_bytes(self.user.pk)),
            "token": token or default_token_generator.make_token(self.user),
            "password": "new-password-123",
            "confirm_password": "new-password-123",
        }

    def test_completed_password_reset_is_logged(self):
        response = self.client.post(
            RESET_URL,
            self._reset_payload(),
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("new-password-123"))
        entry = AuditLog.objects.get()
        self.assertEqual(entry.action, AuditLog.Action.PASSWORD_RESET)
        self.assertEqual(entry.actor, self.user)
        self.assertEqual(entry.school, self.school)
        self.assertEqual(entry.metadata["outcome"], "success")

    def test_rejected_password_reset_is_logged(self):
        response = self.client.post(
            RESET_URL,
            self._reset_payload(token="invalid-token"),
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("correct-password"))
        entry = AuditLog.objects.get()
        self.assertEqual(entry.action, AuditLog.Action.PASSWORD_RESET)
        self.assertEqual(entry.metadata["outcome"], "failed")
        self.assertNotIn("invalid-token", str(entry.metadata))
