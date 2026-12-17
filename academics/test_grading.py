"""Shared grade-band resolution used by both preview and report generation."""
from decimal import Decimal

from django.test import TestCase

from academics.models import GradeScale, GradingSystem
from academics.services import GradingSystemService
from academics.utils import grade_for_score, resolve_grade
from schools.models import School


class GradeForScoreTests(TestCase):
    def setUp(self):
        self.school = School.objects.create(name="Grading School")
        self.system = GradingSystemService.seed_ges_bece(self.school)
        self.scales = list(GradeScale.objects.filter(grading_system=self.system))

    def test_fractional_scores_in_gaps_resolve_to_the_lower_band(self):
        cases = {
            "44.50": "8",
            "44.99": "8",
            "45.00": "7",
            "49.50": "7",
            "50.00": "6",
            "89.50": "2",
            "90.00": "1",
            "100.00": "1",
        }
        for score, expected in cases.items():
            with self.subTest(score=score):
                self.assertEqual(
                    grade_for_score(Decimal(score), self.scales).grade, expected
                )

    def test_out_of_range_scores_and_empty_bands_do_not_resolve(self):
        self.assertIsNone(grade_for_score(Decimal("-1"), self.scales))
        self.assertIsNone(grade_for_score(Decimal("100.01"), self.scales))
        self.assertIsNone(grade_for_score(Decimal("44.50"), []))

    def test_resolve_grade_uses_one_query_and_agrees_with_generation(self):
        with self.assertNumQueries(1):
            grade = resolve_grade(self.system, Decimal("44.50"))

        self.assertEqual(grade.grade, "8")
        self.assertEqual(grade.label, "Lower")
        self.assertEqual(
            grade.grade,
            grade_for_score(Decimal("44.50"), self.scales).grade,
        )
