"""Tests for StudentReport.number_in_class."""
from datetime import date

from django.urls import reverse
from rest_framework.test import APITestCase

from academics.models import AcademicYear, Class, GradingSystem, Term
from accounts.models import User
from exams.models import AssessmentType, ReportScheme, StudentReport
from exams.services.report_generation_service import ReportGenerationService
from schools.models import School
from students.models import Enrollment, Student


class StudentReportNumberInClassTests(APITestCase):
    def setUp(self):
        self.school = School.objects.create(
            name="Report School",
            school_code="RPT",
            email="reports@example.com",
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
            start_date=date(2026, 1, 5),
            end_date=date(2026, 4, 10),
            is_current=True,
        )
        self.klass = Class.objects.create(school=self.school, name="JHS 1")
        self.other_class = Class.objects.create(school=self.school, name="JHS 2")

        assessment = AssessmentType.objects.create(
            school=self.school, name="End of term exam", max_score=100
        )
        self.scheme = ReportScheme.objects.create(
            school=self.school, name="JHS scheme", main_exam=assessment
        )
        self.grading_system = GradingSystem.objects.create(
            school=self.school, name="JHS grading"
        )
        self.admin = User.objects.create_user(
            email="admin@example.com",
            password="password123",
            first_name="Admin",
            last_name="User",
            role=User.Role.ADMIN,
            school=self.school,
        )

        self.ada = self._student("Ada", "Mensah")
        self.kofi = self._student("Kofi", "Boateng")
        self.ama = self._student("Ama", "Owusu")
        for student in (self.ada, self.kofi):
            self._enroll(student, self.klass)

    def _student(self, first_name, last_name):
        return Student.objects.create(
            school=self.school,
            first_name=first_name,
            last_name=last_name,
            gender=Student.Gender.FEMALE,
        )

    def _enroll(self, student, klass, is_active=True):
        return Enrollment.objects.create(
            school=self.school,
            student=student,
            klass=klass,
            academic_year=self.year,
            is_active=is_active,
        )

    def _generate(self):
        return ReportGenerationService.generate(
            school=self.school,
            klass=self.klass,
            report_scheme=self.scheme,
            grading_system=self.grading_system,
            term=self.term,
        )

    def _class_reports(self):
        return StudentReport.objects.filter(
            school=self.school,
            student_class=self.klass,
            term=self.term,
        )

    def test_generation_records_active_class_size(self):
        # Inactive enrollments and enrollments in a different class must not
        # contribute to the size stored on the reports.
        self._enroll(self.ama, self.klass, is_active=False)
        self._enroll(self._student("Yaw", "Asante"), self.other_class)

        result = self._generate()

        self.assertEqual(result["generated"], 2)
        self.assertEqual(
            list(self._class_reports().values_list("number_in_class", flat=True)),
            [2, 2],
        )

    def test_regeneration_refreshes_class_size(self):
        self._generate()
        self._enroll(self.ama, self.klass)

        result = self._generate()

        self.assertEqual(result["generated"], 1)
        self.assertEqual(result["updated"], 2)
        self.assertEqual(self._class_reports().count(), 3)
        self.assertEqual(
            self._class_reports().exclude(number_in_class=3).count(), 0
        )

    def test_report_detail_returns_number_in_class(self):
        self._generate()
        report = self._class_reports().get(student=self.ada)
        self.client.force_authenticate(self.admin)

        response = self.client.get(
            reverse("student-report-detail", args=[report.id])
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["number_in_class"], 2)

    def test_report_list_returns_number_in_class(self):
        self._generate()
        self.client.force_authenticate(self.admin)

        response = self.client.get(
            reverse(
                "class-students-report",
                kwargs={"class_id": self.klass.id, "term_id": self.term.id},
            )
        )

        self.assertEqual(response.status_code, 200)
        results = response.data["data"]["results"]
        self.assertEqual(len(results), 2)
        self.assertTrue(all(row["number_in_class"] == 2 for row in results))
