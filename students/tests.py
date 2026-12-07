
from datetime import date

from django.test import TestCase
from rest_framework.exceptions import PermissionDenied

from accounts.models import User
from schools.models import School
from students.models import Student
from subscriptions.models import (
    Feature,
    Package,
    PackageFeature,
    PackageLimit,
    Subscription,
)
from subscriptions.utils import check_limit
from students.serializers import StudentCreateSerializer, StudentUpdateSerializer


def create_school(name="Quota School", code="QS"):
    return School.objects.create(
        name=name,
        school_code=code,
        email=f"{code.lower()}@example.com",
    )


def create_admin_user(school, email="admin@quota.com"):
    return User.objects.create_user(
        email=email,
        password="password123",
        first_name="Quota",
        last_name="Admin",
        role=User.Role.ADMIN,
        school=school,
    )


class StudentQuotaTests(TestCase):
    """The student cap must be enforced from PackageLimit, not the display column."""

    def setUp(self):
        self.school = create_school()
        self.package = Package.objects.create(
            name="Lite",
            code="lite-quota",
            price="100.00",
            billing_period=Package.BillingPeriod.TERM,
            maximum_students=250,
        )
        PackageFeature.objects.create(
            package=self.package, feature=self._feature("student_management"), is_enabled=True
        )
        PackageLimit.objects.create(
            package=self.package,
            key="max_students",
            name="Maximum Students",
            value=2,
        )
        Subscription.objects.create(
            school=self.school,
            plan=self.package,
            status=Subscription.Status.ACTIVE,
            start_date="2020-01-01T00:00:00Z",
            end_date="2099-01-01T00:00:00Z",
            is_paid=True,
            is_current=True,
        )

    @staticmethod
    def _feature(code):
        feature, _ = Feature.objects.get_or_create(
            code=code,
            defaults={"name": code, "category": "core", "is_active": True},
        )
        return feature

    def _add_students(self, count, student_status=Student.Status.ACTIVE):
        for index in range(count):
            Student.objects.create(
                school=self.school,
                first_name=f"First{index}",
                last_name=f"Last{index}",
                gender=Student.Gender.MALE,
                status=student_status,
            )

    def test_under_the_cap_is_allowed(self):
        self._add_students(1)
        check_limit(self.school, "students")

    def test_reaching_the_cap_is_blocked(self):
        """The Package column says 250; the PackageLimit row (2) is authoritative."""
        self._add_students(2)
        with self.assertRaises(PermissionDenied) as ctx:
            check_limit(self.school, "students")
        self.assertIn("limit (2)", str(ctx.exception))

    def test_inactive_students_do_not_consume_the_cap(self):
        self._add_students(1, Student.Status.ACTIVE)
        self._add_students(5, Student.Status.WITHDRAWN)
        check_limit(self.school, "students")


class StudentIdGenerationTests(TestCase):
    """Generated IDs must never collide, even after deletions or imports."""

    def setUp(self):
        self.school = create_school(name="ID School", code="IDS")

    def _create(self, admission_date=date(2026, 1, 10), student_id=None):
        kwargs = {
            "school": self.school,
            "first_name": "Test",
            "last_name": "Student",
            "gender": Student.Gender.MALE,
            "admission_date": admission_date,
        }
        if student_id is not None:
            kwargs["student_id"] = student_id
        return Student.objects.create(**kwargs)

    def test_skips_number_left_by_a_deleted_student(self):
        first = self._create()
        self._create()
        third = self._create()
        self.assertEqual(third.student_id, "IDS-2026-0003")

        first.delete()
        new = self._create()

        # The count is now 2, but 0003 is still taken, so the next free ID wins.
        self.assertEqual(new.student_id, "IDS-2026-0004")

    def test_skips_existing_number_when_count_is_lower(self):
        # Reported case: only one row for the year, already holding 0002.
        self._create(student_id="IDS-2026-0002")

        new = self._create()

        self.assertEqual(new.student_id, "IDS-2026-0003")

    def test_repeated_creates_never_share_an_id(self):
        ids = [self._create().student_id for _ in range(5)]

        self.assertEqual(len(ids), len(set(ids)))


class StudentDateValidationTests(TestCase):
    def setUp(self):
        self.school = create_school(name="Date Validation School", code="DVS")

    def test_update_accepts_null_optional_dates(self):
        serializer = StudentUpdateSerializer(
            data={"admission_date": None, "date_of_birth": None},
            partial=True,
        )

        self.assertTrue(serializer.is_valid(), serializer.errors)

    def test_create_accepts_null_optional_dates(self):
        serializer = StudentCreateSerializer(
            data={"admission_date": None, "date_of_birth": None},
            context={"school": self.school},
            partial=True,
        )

        self.assertTrue(serializer.is_valid(), serializer.errors)
