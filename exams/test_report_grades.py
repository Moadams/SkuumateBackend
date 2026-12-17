"""Report generation must resolve grades exactly like the preview endpoint."""
from datetime import date
from decimal import Decimal

from django.test import TestCase

from academics.models import AcademicYear, Class, Subject, Term
from academics.services import GradingSystemService
from academics.utils import resolve_grade
from exams.models import (
    AssessmentType,
    ReportScheme,
    StudentMark,
    StudentReportSubjectScore,
)
from exams.services.report_generation_service import ReportGenerationService
from schools.models import School
from students.models import Enrollment, Student


class ReportGenerationGradeTests(TestCase):
    def setUp(self):
        self.school = School.objects.create(name="Grade School")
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
        subject = Subject.objects.create(
            school=self.school, name="Mathematics", code="MTH"
        )
        assessment = AssessmentType.objects.create(
            school=self.school, name="End of term exam", max_score=100
        )
        self.scheme = ReportScheme.objects.create(
            school=self.school, name="JHS scheme", main_exam=assessment
        )
        self.grading_system = GradingSystemService.seed_ges_bece(self.school)

        self.student = Student.objects.create(
            school=self.school,
            first_name="Ada",
            last_name="Mensah",
            gender=Student.Gender.FEMALE,
        )
        Enrollment.objects.create(
            school=self.school,
            student=self.student,
            klass=self.klass,
            academic_year=self.year,
            is_active=True,
        )
        # 89 * 50% exam scaling = 44.50: a fractional total in the gap between
        # the 40.00-44.00 and 45.00-49.00 bands.
        StudentMark.objects.create(
            school=self.school,
            student=self.student,
            academic_year=self.year,
            term=self.term,
            subject=subject,
            assessment=assessment,
            student_class=self.klass,
            score=Decimal("89.00"),
        )

    def test_generated_grade_matches_preview_for_fractional_total(self):
        ReportGenerationService.generate(
            school=self.school,
            klass=self.klass,
            report_scheme=self.scheme,
            grading_system=self.grading_system,
            term=self.term,
        )

        score = StudentReportSubjectScore.objects.get(student=self.student)
        self.assertEqual(score.total_score, Decimal("44.50"))
        self.assertEqual(
            score.grade, resolve_grade(self.grading_system, Decimal("44.50")).grade
        )
        self.assertEqual(score.grade, "8")
