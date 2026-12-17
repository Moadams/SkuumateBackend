from datetime import date, timedelta

from django.utils import timezone
from rest_framework.test import APITestCase

from academics.models import AcademicYear, Class, Term
from accounts.models import User
from attendance.models import Attendance
from schools.models import School
from students.models import Enrollment, Student
from subscriptions.models import Feature, Package, PackageFeature, Subscription


MATRIX_URL = "/api/v1/attendance/matrix/"
MARK_URL = "/api/v1/attendance/mark/"


def make_school(name, code, email):
    return School.objects.create(name=name, school_code=code, email=email)


def grant_attendance(school, code="attendance-plan"):
    package, _ = Package.objects.get_or_create(
        code=code,
        defaults={
            "name": "Attendance Test Plan",
            "price": "0.00",
            "billing_period": Package.BillingPeriod.TERM,
        },
    )
    feature, _ = Feature.objects.get_or_create(
        code="attendance",
        defaults={"name": "Attendance", "category": "core", "is_active": True},
    )
    PackageFeature.objects.get_or_create(
        package=package, feature=feature, defaults={"is_enabled": True}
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


class AttendanceMatrixTests(APITestCase):
    def setUp(self):
        self.school = make_school("Matrix School", "MTRX", "matrix@example.com")
        self.other_school = make_school("Other School", "OTHR", "other@example.com")
        grant_attendance(self.school)
        grant_attendance(self.other_school, code="attendance-plan-other")

        self.admin = User.objects.create_user(
            email="admin@example.com",
            password="password123",
            first_name="Admin",
            last_name="User",
            role=User.Role.ADMIN,
            school=self.school,
        )
        self.teacher = User.objects.create_user(
            email="teacher@example.com",
            password="password123",
            first_name="Teacher",
            last_name="User",
            role=User.Role.TEACHER,
            school=self.school,
        )
        self.other_admin = User.objects.create_user(
            email="other-admin@example.com",
            password="password123",
            first_name="Other",
            last_name="Admin",
            role=User.Role.ADMIN,
            school=self.other_school,
        )

        self.year = AcademicYear.objects.create(
            school=self.school,
            name="2026/2027",
            start_date=date(2026, 1, 1),
            end_date=date(2026, 12, 31),
            is_current=True,
        )
        self.term = Term.objects.create(
            school=self.school,
            academic_year=self.year,
            name=Term.TermName.TERM_1,
            start_date=date(2026, 1, 1),
            end_date=date(2026, 4, 30),
            is_current=True,
        )
        self.klass = Class.objects.create(school=self.school, name="JHS 1")
        self.other_klass = Class.objects.create(school=self.other_school, name="JHS 9")

        self.ada = Student.objects.create(
            school=self.school,
            first_name="Ada",
            last_name="Mensah",
            gender=Student.Gender.FEMALE,
        )
        self.kofi = Student.objects.create(
            school=self.school,
            first_name="Kofi",
            last_name="Boateng",
            gender=Student.Gender.MALE,
        )
        Enrollment.objects.create(
            school=self.school,
            student=self.ada,
            klass=self.klass,
            academic_year=self.year,
            is_active=True,
        )
        Enrollment.objects.create(
            school=self.school,
            student=self.kofi,
            klass=self.klass,
            academic_year=self.year,
            is_active=True,
        )

        Attendance.objects.create(
            school=self.school,
            student=self.ada,
            klass=self.klass,
            term=self.term,
            date=date(2026, 1, 6),
            status=Attendance.Status.PRESENT,
            recorded_by=self.teacher,
        )
        Attendance.objects.create(
            school=self.school,
            student=self.kofi,
            klass=self.klass,
            term=self.term,
            date=date(2026, 1, 7),
            status=Attendance.Status.ABSENT,
            recorded_by=self.teacher,
        )

    def test_school_admin_can_view_matrix_but_missing_day_is_null(self):
        self.client.force_authenticate(self.admin)

        response = self.client.get(
            MATRIX_URL,
            {
                "class_id": str(self.klass.id),
                "term_id": str(self.term.id),
                "date_from": "2026-01-06",
                "date_to": "2026-01-07",
            },
        )

        self.assertEqual(response.status_code, 200)
        data = response.data["data"]
        self.assertEqual(data["dates"], ["2026-01-06", "2026-01-07"])
        self.assertEqual(len(data["students"]), 2)

        ada = next(row for row in data["students"] if row["student_id"] == str(self.ada.id))
        kofi = next(row for row in data["students"] if row["student_id"] == str(self.kofi.id))
        self.assertEqual(ada["attendance"]["2026-01-06"]["status"], "present")
        self.assertIsNone(ada["attendance"]["2026-01-07"])
        self.assertIsNone(kofi["attendance"]["2026-01-06"])
        self.assertEqual(kofi["attendance"]["2026-01-07"]["status"], "absent")

    def test_school_admin_cannot_mark_attendance(self):
        self.client.force_authenticate(self.admin)

        response = self.client.post(
            MARK_URL,
            {
                "class_id": str(self.klass.id),
                "term_id": str(self.term.id),
                "date": "2026-01-08",
                "records": [
                    {"student_id": str(self.ada.id), "status": "present"},
                    {"student_id": str(self.kofi.id), "status": "late"},
                ],
            },
            format="json",
        )

        self.assertEqual(response.status_code, 403)
        self.assertFalse(
            Attendance.objects.filter(school=self.school, date=date(2026, 1, 8)).exists()
        )

    def test_school_admin_cannot_update_attendance_record(self):
        record = Attendance.objects.get(student=self.ada, date=date(2026, 1, 6))
        self.client.force_authenticate(self.admin)

        response = self.client.patch(
            f"/api/v1/attendance/{record.id}/",
            {"status": "absent"},
            format="json",
        )

        self.assertEqual(response.status_code, 403)
        record.refresh_from_db()
        self.assertEqual(record.status, Attendance.Status.PRESENT)

    def test_cross_school_class_cannot_be_queried(self):
        self.client.force_authenticate(self.other_admin)

        response = self.client.get(
            MATRIX_URL,
            {
                "class_id": str(self.klass.id),
                "term_id": str(self.term.id),
                "date_from": "2026-01-06",
                "date_to": "2026-01-07",
            },
        )

        self.assertEqual(response.status_code, 404)
