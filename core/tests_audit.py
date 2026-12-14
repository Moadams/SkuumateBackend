from datetime import timedelta
from io import StringIO
from unittest.mock import Mock

from django.core.management import call_command
from django.http import HttpResponse
from django.test import RequestFactory
from django.utils import timezone
from rest_framework.test import APITestCase

from accounts.models import User
from core.middleware import AuditLogMiddleware
from core.models import AuditLog
from schools.models import School
from subscriptions.models import Feature, Package, PackageFeature, Subscription

AUDIT_URL = "/api/v1/audit-logs/"
BULK_DELETE_URL = "/api/v1/audit-logs/bulk-delete/"
CLEAR_URL = "/api/v1/audit-logs/clear/"


def make_school(name, code, email):
    return School.objects.create(name=name, school_code=code, email=email)


def grant_audit_access(school, code="audit-plan"):
    package, _ = Package.objects.get_or_create(
        code=code,
        defaults={"name": "Audit Test Plan"},
    )
    feature, _ = Feature.objects.get_or_create(
        code="activity_logs",
        defaults={"name": "Activity logs"},
    )
    PackageFeature.objects.get_or_create(
        package=package,
        feature=feature,
        defaults={"is_enabled": True},
    )
    today = timezone.localdate()
    return Subscription.objects.create(
        school=school,
        plan=package,
        status=Subscription.Status.ACTIVE,
        is_current=True,
        start_date=today,
        end_date=today + timedelta(days=90),
    )


def make_admin(school, email):
    return User.objects.create_user(
        email=email,
        password="correct-password",
        first_name="School",
        last_name="Admin",
        role=User.Role.ADMIN,
        school=school,
    )


def make_superadmin(email="root@example.com"):
    return User.objects.create_user(
        email=email,
        password="correct-password",
        first_name="Platform",
        last_name="Root",
        role=User.Role.SUPERADMIN,
        school=None,
        is_superuser=True,
    )


class AuditLogMiddlewareTests(APITestCase):
    def _run(self, request):
        middleware = AuditLogMiddleware(lambda req: HttpResponse(status=201))
        return middleware(request)

    def test_write_request_creates_generic_entry(self):
        request = RequestFactory().post("/api/v1/students/")
        request.request_id = "abc123"
        request.resolver_match = Mock(url_name="student-list-create")

        self._run(request)

        entry = AuditLog.objects.get()
        self.assertEqual(entry.action, AuditLog.Action.CREATE)
        self.assertEqual(entry.resource, "student-list-create")
        self.assertEqual(entry.method, "POST")
        self.assertEqual(entry.path, "/api/v1/students/")
        self.assertEqual(entry.status_code, 201)
        self.assertEqual(entry.request_id, "abc123")
        self.assertGreaterEqual(entry.duration_ms, 0)

    def test_unhandled_exception_is_recorded_with_a_500(self):
        request = RequestFactory().post("/api/v1/students/")
        request.request_id = "err123"
        request.resolver_match = Mock(url_name="student-list-create")

        def boom(request):
            raise RuntimeError("boom")

        with self.assertRaises(RuntimeError):
            AuditLogMiddleware(boom)(request)

        entry = AuditLog.objects.get()
        self.assertEqual(entry.method, "POST")
        self.assertEqual(entry.status_code, 500)
        self.assertEqual(entry.request_id, "err123")

    def test_safe_method_is_not_logged(self):
        self._run(RequestFactory().get("/api/v1/students/"))
        self.assertFalse(AuditLog.objects.exists())

    def test_structured_entry_suppresses_the_generic_one(self):
        request = RequestFactory().post("/api/v1/students/")
        request.resolver_match = Mock(url_name="student-list-create")

        def structured(request):
            request._audit_logged = True
            return HttpResponse(status=201)

        AuditLogMiddleware(structured)(request)
        self.assertFalse(AuditLog.objects.exists())

    def test_middleware_is_wired_into_the_request_stack(self):
        response = self.client.post(
            "/api/v1/auth/refresh/",
            {"refresh": "not-a-token"},
            format="json",
        )

        self.assertEqual(response.status_code, 401)
        entry = AuditLog.objects.get()
        self.assertEqual(entry.path, "/api/v1/auth/refresh/")
        self.assertEqual(entry.status_code, 401)
        self.assertTrue(entry.request_id)


class AuditLogListAccessTests(APITestCase):
    def setUp(self):
        self.school_a = make_school("Springfield", "SPR", "spring@example.com")
        self.school_b = make_school("Shelbyville", "SHB", "shelby@example.com")
        grant_audit_access(self.school_a)
        self.admin_a = make_admin(self.school_a, "admin-a@example.com")
        self.admin_b = make_admin(self.school_b, "admin-b@example.com")
        self.teacher = User.objects.create_user(
            email="teacher@example.com",
            password="correct-password",
            first_name="T",
            last_name="Teacher",
            role=User.Role.TEACHER,
            school=self.school_a,
        )
        self.superadmin = make_superadmin()

        self.log_a = AuditLog.objects.create(
            action=AuditLog.Action.LOGIN,
            resource="User",
            school=self.school_a,
            actor=self.admin_a,
            description="A logged in",
        )
        self.log_b = AuditLog.objects.create(
            action=AuditLog.Action.CREATE,
            resource="Student",
            school=self.school_b,
            actor=self.admin_b,
            description="B created a student",
        )

    def test_school_admin_only_sees_own_school(self):
        self.client.force_authenticate(self.admin_a)

        response = self.client.get(AUDIT_URL)

        self.assertEqual(response.status_code, 200)
        results = response.data["data"]["results"]
        self.assertEqual([row["id"] for row in results], [str(self.log_a.id)])
        self.assertEqual(results[0]["school_name"], "Springfield")

    def test_superadmin_sees_every_school(self):
        self.client.force_authenticate(self.superadmin)

        response = self.client.get(AUDIT_URL)

        self.assertEqual(response.status_code, 200)
        ids = {row["id"] for row in response.data["data"]["results"]}
        self.assertEqual(ids, {str(self.log_a.id), str(self.log_b.id)})

    def test_non_admin_is_forbidden(self):
        self.client.force_authenticate(self.teacher)

        response = self.client.get(AUDIT_URL)

        self.assertEqual(response.status_code, 403)

    def test_filters_on_log_fields(self):
        self.client.force_authenticate(self.superadmin)

        response = self.client.get(AUDIT_URL, {"action": "create"})

        self.assertEqual(response.status_code, 200)
        results = response.data["data"]["results"]
        self.assertEqual([row["id"] for row in results], [str(self.log_b.id)])

    def test_filter_cannot_widen_the_school_scope(self):
        self.client.force_authenticate(self.admin_a)

        response = self.client.get(AUDIT_URL, {"school": str(self.school_b.id)})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["data"]["count"], 0)

    def test_unknown_filter_field_is_a_validation_error(self):
        self.client.force_authenticate(self.superadmin)

        response = self.client.get(AUDIT_URL, {"nope": "x"})

        self.assertEqual(response.status_code, 400)

    def test_update_is_not_supported(self):
        self.client.force_authenticate(self.superadmin)

        response = self.client.put(AUDIT_URL, {}, format="json")

        self.assertEqual(response.status_code, 405)


class AuditLogDeleteTests(APITestCase):
    def setUp(self):
        self.school_a = make_school("Springfield", "SPR", "spring@example.com")
        self.school_b = make_school("Shelbyville", "SHB", "shelby@example.com")
        grant_audit_access(self.school_a)
        self.admin_a = make_admin(self.school_a, "admin-a@example.com")
        self.superadmin = make_superadmin()

        self.log_a = AuditLog.objects.create(
            action=AuditLog.Action.LOGIN,
            resource="User",
            school=self.school_a,
            description="A",
        )
        self.log_b = AuditLog.objects.create(
            action=AuditLog.Action.CREATE,
            resource="Student",
            school=self.school_b,
            description="B",
        )

    def test_school_admin_bulk_delete_is_scoped(self):
        self.client.force_authenticate(self.admin_a)

        response = self.client.post(
            BULK_DELETE_URL,
            {"ids": [str(self.log_a.id), str(self.log_b.id)]},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["data"]["deleted"], 1)
        self.assertFalse(AuditLog.objects.filter(id=self.log_a.id).exists())
        self.assertTrue(AuditLog.objects.filter(id=self.log_b.id).exists())

    def test_superadmin_bulk_delete_crosses_schools(self):
        self.client.force_authenticate(self.superadmin)

        response = self.client.post(
            BULK_DELETE_URL,
            {"ids": [str(self.log_a.id), str(self.log_b.id)]},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["data"]["deleted"], 2)
        # The deletion itself leaves one platform-level trail entry.
        self.assertEqual(AuditLog.objects.count(), 1)
        self.assertEqual(AuditLog.objects.get().resource, "AuditLog")

    def test_bulk_delete_requires_a_filter(self):
        self.client.force_authenticate(self.superadmin)

        response = self.client.post(BULK_DELETE_URL, {}, format="json")

        self.assertEqual(response.status_code, 400)
        self.assertTrue(AuditLog.objects.exists())

    def test_bulk_delete_rejects_two_filters(self):
        self.client.force_authenticate(self.superadmin)

        response = self.client.post(
            BULK_DELETE_URL,
            {"ids": [str(self.log_a.id)], "older_than_days": 30},
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertTrue(AuditLog.objects.exists())

    def test_bulk_delete_rejects_delete_all_with_another_filter(self):
        self.client.force_authenticate(self.superadmin)

        response = self.client.post(
            BULK_DELETE_URL,
            {"delete_all": True, "ids": [str(self.log_a.id)]},
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        # Both seeded rows survive; the rejected request is itself audited by
        # the generic middleware entry, so only assert on the seeded ids.
        self.assertEqual(
            AuditLog.objects.filter(
                id__in=[self.log_a.id, self.log_b.id]
            ).count(),
            2,
        )

    def test_bulk_delete_before_a_date(self):
        AuditLog.objects.filter(id=self.log_a.id).update(
            timestamp=timezone.now() - timedelta(days=40)
        )
        self.client.force_authenticate(self.superadmin)
        cutoff = timezone.localdate() - timedelta(days=30)

        response = self.client.post(
            BULK_DELETE_URL,
            {"before": cutoff.isoformat()},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["data"]["deleted"], 1)
        self.assertFalse(AuditLog.objects.filter(id=self.log_a.id).exists())
        self.assertTrue(AuditLog.objects.filter(id=self.log_b.id).exists())

    def test_bulk_delete_older_than_days(self):
        AuditLog.objects.filter(id=self.log_a.id).update(
            timestamp=timezone.now() - timedelta(days=40)
        )
        self.client.force_authenticate(self.superadmin)

        response = self.client.post(
            BULK_DELETE_URL,
            {"older_than_days": 30},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["data"]["deleted"], 1)
        self.assertFalse(AuditLog.objects.filter(id=self.log_a.id).exists())
        self.assertTrue(AuditLog.objects.filter(id=self.log_b.id).exists())

    def test_clear_is_scoped_and_leaves_a_trail(self):
        self.client.force_authenticate(self.admin_a)

        response = self.client.delete(CLEAR_URL)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["data"]["deleted"], 1)
        self.assertTrue(AuditLog.objects.filter(id=self.log_b.id).exists())
        remaining = AuditLog.objects.filter(school=self.school_a)
        self.assertEqual(remaining.count(), 1)
        self.assertEqual(remaining.get().action, AuditLog.Action.DELETE)
        self.assertEqual(remaining.get().resource, "AuditLog")

    def test_superadmin_clear_removes_every_school(self):
        self.client.force_authenticate(self.superadmin)

        response = self.client.delete(CLEAR_URL)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["data"]["deleted"], 2)
        platform_entries = AuditLog.objects.filter(school__isnull=True)
        self.assertEqual(platform_entries.count(), 1)
        self.assertEqual(platform_entries.get().action, AuditLog.Action.DELETE)


class AuditLogPurgeCommandTests(APITestCase):
    def test_purge_removes_only_rows_past_the_window(self):
        school = make_school("Springfield", "SPR", "spring@example.com")
        old = AuditLog.objects.create(
            action=AuditLog.Action.OTHER,
            resource="Old",
            school=school,
        )
        recent = AuditLog.objects.create(
            action=AuditLog.Action.OTHER,
            resource="Recent",
            school=school,
        )
        AuditLog.objects.filter(id=old.id).update(
            timestamp=timezone.now() - timedelta(days=91)
        )

        output = StringIO()
        call_command("purge_audit_logs", days=90, stdout=output)

        self.assertFalse(AuditLog.objects.filter(id=old.id).exists())
        self.assertTrue(AuditLog.objects.filter(id=recent.id).exists())
        self.assertIn("Deleted 1 audit log entries", output.getvalue())

    def test_dry_run_keeps_rows(self):
        school = make_school("Springfield", "SPR", "spring@example.com")
        old = AuditLog.objects.create(
            action=AuditLog.Action.OTHER,
            resource="Old",
            school=school,
        )
        AuditLog.objects.filter(id=old.id).update(
            timestamp=timezone.now() - timedelta(days=91)
        )

        output = StringIO()
        call_command("purge_audit_logs", days=90, dry_run=True, stdout=output)

        self.assertTrue(AuditLog.objects.filter(id=old.id).exists())
        payload = output.getvalue()
        self.assertIn("would be deleted", payload)
