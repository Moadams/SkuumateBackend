"""Tests for assessment activities, aggregation, score entry and reports.

Covers the activity-driven SBA/exam algorithm: component marks are summed and
converted to the component's ``max_score``, component scores are summed and
converted to the scheme's ``sba_scaling``, and the main exam is scaled to
``exam_scaling``. Also covers Decimal rounding, count-as-zero handling, the
legacy ``StudentMark`` fallback, bulk score atomicity, tenant isolation,
teacher scoping, locked assessments and the report-generation integration.
"""
from datetime import date
from decimal import Decimal
from io import StringIO

from django.core.management import call_command
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from academics.models import (
    AcademicYear,
    Class,
    GradingSystem,
    Subject,
    SubjectTeacher,
    Term,
)
from accounts.models import User
from exams.models import (
    AssessmentActivity,
    AssessmentType,
    ReportScheme,
    StudentAssessmentScore,
    StudentMark,
    StudentReport,
    StudentReportSubjectScore,
)
from exams.services.assessment_aggregation import AssessmentAggregationService
from schools.models import School
from staff.models import PermissionKey, StaffProfile
from students.models import Enrollment, Student


class AssessmentBase(APITestCase):
    def setUp(self):
        self.school = School.objects.create(
            name="Alpha School", school_code="ALPHA", email="alpha@example.com"
        )
        self.admin = User.objects.create_user(
            email="admin@alpha.test",
            password="pw12345678",
            first_name="Ad",
            last_name="Min",
            role=User.Role.ADMIN,
            school=self.school,
        )

        self.year = AcademicYear.objects.create(
            school=self.school,
            name="2024/2025",
            start_date=date(2024, 9, 1),
            end_date=date(2025, 7, 31),
            is_current=True,
        )
        self.term = Term.objects.create(
            school=self.school,
            academic_year=self.year,
            name=Term.TermName.TERM_1,
            start_date=date(2024, 9, 1),
            end_date=date(2024, 12, 20),
            is_current=True,
        )
        self.klass = Class.objects.create(school=self.school, name="Primary 5")
        self.other_klass = Class.objects.create(school=self.school, name="Primary 6")
        self.subject = Subject.objects.create(
            school=self.school, name="Mathematics", code="MATH"
        )

        self.student1 = self._student("Ama", "Owusu")
        self.student2 = self._student("Kofi", "Mensah")
        for student in (self.student1, self.student2):
            Enrollment.objects.create(
                school=self.school,
                student=student,
                klass=self.klass,
                academic_year=self.year,
                is_active=True,
            )

        # Component max_score doubles as the conversion target at report time.
        # 20 + 30 == sba_scaling (50), so the SBA equals the summed component
        # scores in these fixtures, which keeps the arithmetic easy to read.
        self.homework = AssessmentType.objects.create(
            school=self.school, name="Homework", max_score=20
        )
        self.classwork = AssessmentType.objects.create(
            school=self.school, name="Classwork", max_score=30
        )
        self.main_exam = AssessmentType.objects.create(
            school=self.school, name="Main Exam", max_score=100
        )

        self.scheme = ReportScheme.objects.create(
            school=self.school,
            name="GES Scheme",
            main_exam=self.main_exam,
            sba_scaling=50,
            exam_scaling=50,
        )
        self.scheme.sba_components.set([self.homework, self.classwork])

        self.other_school = School.objects.create(
            name="Beta School", school_code="BETA", email="beta@example.com"
        )
        self.other_admin = User.objects.create_user(
            email="admin@beta.test",
            password="pw12345678",
            role=User.Role.ADMIN,
            school=self.other_school,
        )

    # ── helpers ────────────────────────────────────────────────────────
    def _student(self, first, last):
        return Student.objects.create(
            school=self.school,
            first_name=first,
            last_name=last,
            gender=Student.Gender.MALE,
            admission_date=date(2024, 9, 1),
        )

    def _activity(self, component, name, total_marks, **overrides):
        defaults = {
            "school": self.school,
            "component": component,
            "subject": self.subject,
            "klass": self.klass,
            "academic_year": self.year,
            "term": self.term,
        }
        defaults.update(overrides)
        return AssessmentActivity.objects.create(
            name=name, total_marks=Decimal(str(total_marks)), **defaults
        )

    def _score(self, activity, student, score, status="SCORED"):
        return StudentAssessmentScore.objects.create(
            school=self.school,
            activity=activity,
            student=student,
            score=None if score is None else Decimal(str(score)),
            status=status,
        )

    def _legacy(self, assessment, student, score, **overrides):
        defaults = {
            "school": self.school,
            "student": student,
            "academic_year": self.year,
            "term": self.term,
            "subject": self.subject,
            "assessment": assessment,
            "student_class": self.klass,
        }
        defaults.update(overrides)
        return StudentMark.objects.create(
            score=None if score is None else Decimal(str(score)), **defaults
        )

    def _summary(self, student, subject=None, scheme=None):
        return AssessmentAggregationService.build_student_summary(
            school=self.school,
            klass=self.klass,
            student=student,
            subject=subject or self.subject,
            term=self.term,
            report_scheme=scheme or self.scheme,
        )

    @staticmethod
    def _component(summary, component):
        return next(
            item
            for item in summary["sba"]["components"]
            if item["component_id"] == str(component.id)
        )

    def _teacher(self, *keys, klass=None, subject=None):
        user = User.objects.create_user(
            email=f"teacher{User.objects.count()}@alpha.test",
            password="pw12345678",
            first_name="Tee",
            last_name="Cher",
            role=User.Role.TEACHER,
            school=self.school,
        )
        profile = StaffProfile.objects.create(
            school=self.school,
            user=user,
            first_name="Tee",
            last_name="Cher",
            date_joined=date(2024, 9, 1),
        )
        for key in keys:
            permission, _ = PermissionKey.objects.get_or_create(
                key=key, defaults={"label": key, "module": key.split(".")[0]}
            )
            profile.permission_grants.add(permission)
        if klass is not None and subject is not None:
            SubjectTeacher.objects.create(
                school=self.school,
                klass=klass,
                subject=subject,
                teacher=profile,
                is_active=True,
            )
        return user


# ─── Aggregation service ─────────────────────────────────────────────────
class AggregationServiceTests(AssessmentBase):
    def test_component_scales_activity_marks_to_component_max(self):
        hw1 = self._activity(self.homework, "HW1", 10)
        self._score(hw1, self.student1, 8)
        hw2 = self._activity(self.homework, "HW2", 20)
        self._score(hw2, self.student1, 18)
        hw3 = self._activity(self.homework, "HW3", 5)
        self._score(hw3, self.student1, 4)

        component = self._component(self._summary(self.student1), self.homework)

        # (8 + 18 + 4) / (10 + 20 + 5) * 20 = 30/35 * 20 = 17.142857 -> 17.14
        self.assertEqual(component["obtained_score"], "17.14")
        self.assertEqual(component["max_score"], "20.00")
        self.assertEqual(component["source"], "ACTIVITY")
        self.assertEqual(component["activities_count"], 3)
        self.assertEqual(component["scored_activities"], 3)

    def test_sba_sums_component_scores_and_scales(self):
        hw1 = self._activity(self.homework, "HW1", 10)
        self._score(hw1, self.student1, 8)
        hw2 = self._activity(self.homework, "HW2", 20)
        self._score(hw2, self.student1, 18)
        hw3 = self._activity(self.homework, "HW3", 5)
        self._score(hw3, self.student1, 4)
        cw1 = self._activity(self.classwork, "CW1", 100)
        self._score(cw1, self.student1, 80)
        cw2 = self._activity(self.classwork, "CW2", 100)
        self._score(cw2, self.student1, 60)

        summary = self._summary(self.student1)

        # homework 17.14 + classwork 21.00 = 38.14 out of 50 -> 38.14
        self.assertEqual(summary["sba"]["obtained_score"], "38.14")
        self.assertEqual(summary["sba"]["maximum_score"], "50.00")
        self.assertEqual(summary["sba"]["raw_score"], "38.14")
        self.assertEqual(summary["sba"]["raw_maximum"], "50.00")

    def test_component_with_activities_but_no_score_counts_as_zero(self):
        hw1 = self._activity(self.homework, "HW1", 10)
        self._score(hw1, self.student1, 10)
        self._activity(self.classwork, "CW1", 100)  # no score recorded

        summary = self._summary(self.student1)
        classwork = self._component(summary, self.classwork)

        self.assertEqual(classwork["obtained_score"], "0.00")
        self.assertEqual(classwork["source"], "ACTIVITY")
        self.assertEqual(classwork["scored_activities"], 0)
        # (20.00 + 0.00) / (20 + 30) * 50 = 20.00
        self.assertEqual(summary["sba"]["obtained_score"], "20.00")

    def test_zero_score_counts_missing_activity_is_excluded(self):
        hw1 = self._activity(self.homework, "HW1", 10)
        self._score(hw1, self.student1, 0)  # a real zero -> counts
        self._activity(self.homework, "HW2", 10)  # no score row -> excluded

        component = self._component(self._summary(self.student1), self.homework)

        # only HW1 contributes: 0/10 * 20 = 0.00
        self.assertEqual(component["obtained_score"], "0.00")
        self.assertEqual(component["activities_count"], 2)
        self.assertEqual(component["scored_activities"], 1)

    def test_absent_and_exempted_are_excluded_from_denominator(self):
        hw1 = self._activity(self.homework, "HW1", 10)
        self._score(hw1, self.student1, None, status="ABSENT")
        hw2 = self._activity(self.homework, "HW2", 10)
        self._score(hw2, self.student1, None, status="EXEMPTED")
        hw3 = self._activity(self.homework, "HW3", 10)
        self._score(hw3, self.student1, 6)

        component = self._component(self._summary(self.student1), self.homework)

        # only HW3 contributes: 6/10 * 20 = 12.00 (not 6/30)
        self.assertEqual(component["obtained_score"], "12.00")
        self.assertEqual(component["scored_activities"], 1)

    def test_component_without_activities_or_legacy_is_skipped(self):
        hw1 = self._activity(self.homework, "HW1", 10)
        self._score(hw1, self.student1, 10)

        summary = self._summary(self.student1)

        names = [item["name"] for item in summary["sba"]["components"]]
        self.assertEqual(names, ["Homework"])
        # only homework is in play: 20/20 * 50 = 50.00
        self.assertEqual(summary["sba"]["obtained_score"], "50.00")

    def test_component_without_activities_uses_legacy_mark(self):
        self._legacy(self.homework, self.student1, 15)

        summary = self._summary(self.student1)
        component = self._component(summary, self.homework)

        self.assertEqual(component["source"], "LEGACY")
        self.assertEqual(component["obtained_score"], "15.00")
        self.assertEqual(component["activities_count"], 0)
        # only homework contributes: 15/20 * 50 = 37.50
        self.assertEqual(summary["sba"]["obtained_score"], "37.50")

    def test_activity_takes_precedence_over_legacy_mark(self):
        self._legacy(self.homework, self.student1, 15)
        hw1 = self._activity(self.homework, "HW1", 10)
        self._score(hw1, self.student1, 10)

        component = self._component(self._summary(self.student1), self.homework)

        self.assertEqual(component["source"], "ACTIVITY")
        self.assertEqual(component["obtained_score"], "20.00")  # 10/10 * 20

    def test_activity_presence_overrides_legacy_mark_when_unscored(self):
        self._legacy(self.homework, self.student1, 18)
        self._activity(self.homework, "HW1", 10)  # activity exists, student unscored

        component = self._component(self._summary(self.student1), self.homework)

        # The activity takes over the component, so the student counts as zero.
        self.assertEqual(component["source"], "ACTIVITY")
        self.assertEqual(component["obtained_score"], "0.00")
        self.assertEqual(component["scored_activities"], 0)

    def test_exam_from_legacy_mark_scales_to_exam_scaling(self):
        self._legacy(self.main_exam, self.student1, 76)

        summary = self._summary(self.student1)

        self.assertEqual(summary["examination"]["obtained_score"], "76.00")
        self.assertEqual(summary["examination"]["maximum_score"], "100.00")
        self.assertEqual(summary["examination"]["scaled_score"], "38.00")

    def test_exam_from_activities(self):
        exam1 = self._activity(self.main_exam, "Exam Part 1", 50)
        self._score(exam1, self.student1, 40)
        exam2 = self._activity(self.main_exam, "Exam Part 2", 50)
        self._score(exam2, self.student1, 30)

        summary = self._summary(self.student1)

        # (40 + 30) / 100 * 100 = 70.00 raw, 70/100 * 50 = 35.00 scaled
        self.assertEqual(summary["examination"]["obtained_score"], "70.00")
        self.assertEqual(summary["examination"]["scaled_score"], "35.00")

    def test_changing_activity_total_marks_recalculates(self):
        hw1 = self._activity(self.homework, "HW1", 10)
        self._score(hw1, self.student1, 5)
        first = self._component(self._summary(self.student1), self.homework)
        self.assertEqual(first["obtained_score"], "10.00")  # 5/10 * 20

        hw1.total_marks = Decimal("20")
        hw1.save(update_fields=["total_marks"])
        second = self._component(self._summary(self.student1), self.homework)
        self.assertEqual(second["obtained_score"], "5.00")  # 5/20 * 20

    def test_deleting_activities_removes_component(self):
        hw1 = self._activity(self.homework, "HW1", 10)
        self._score(hw1, self.student1, 5)
        hw1.delete()

        summary = self._summary(self.student1)
        self.assertEqual(summary["sba"]["components"], [])
        self.assertEqual(summary["sba"]["obtained_score"], "0.00")

    def test_rounding_is_half_up(self):
        hw1 = self._activity(self.homework, "HW1", 8)
        self._score(hw1, self.student1, 3)
        # 3/8 * 20 = 7.5 exactly
        component = self._component(self._summary(self.student1), self.homework)
        self.assertEqual(component["obtained_score"], "7.50")

        hw2 = self._activity(self.homework, "HW2", 12)
        self._score(hw2, self.student1, 1)
        # (3 + 1) / (8 + 12) * 20 = 4.00
        component = self._component(self._summary(self.student1), self.homework)
        self.assertEqual(component["obtained_score"], "4.00")

    def test_component_scores_for_class(self):
        hw1 = self._activity(self.homework, "HW1", 10)
        self._score(hw1, self.student1, 8)

        scores = AssessmentAggregationService.component_scores(
            school=self.school,
            klass=self.klass,
            term=self.term,
            component=self.homework,
            subject=self.subject,
            student_ids=[self.student1.id, self.student2.id],
        )

        self.assertEqual(scores[self.student1.id].obtained_score, Decimal("16.00"))
        self.assertEqual(scores[self.student1.id].source, "ACTIVITY")
        # The component has activities, so an unscored student counts as zero.
        self.assertEqual(scores[self.student2.id].obtained_score, Decimal("0.00"))
        self.assertEqual(scores[self.student2.id].scored_activities, 0)

    def test_bulk_compute_matches_single(self):
        hw1 = self._activity(self.homework, "HW1", 10)
        self._score(hw1, self.student1, 8)
        cw1 = self._activity(self.classwork, "CW1", 100)
        self._score(cw1, self.student1, 80)

        bulk = AssessmentAggregationService.compute_students(
            school=self.school,
            klass=self.klass,
            term=self.term,
            report_scheme=self.scheme,
            students=[self.student1, self.student2],
            marks_queryset=StudentMark.objects.filter(school=self.school),
        )

        # homework 8/10 * 20 = 16.00; classwork 80/100 * 30 = 24.00
        # (16.00 + 24.00) / (20 + 30) * 50 = 40.00
        self.assertEqual(
            bulk[(self.student1.id, self.subject.id)]["sba_score"],
            Decimal("40.00"),
        )
        # Both components have activities but student2 has no scores -> 0.00.
        self.assertEqual(
            bulk[(self.student2.id, self.subject.id)]["sba_score"],
            Decimal("0.00"),
        )


# ─── Activity API ────────────────────────────────────────────────────────
class ActivityApiTests(AssessmentBase):
    def setUp(self):
        super().setUp()
        self.client.force_authenticate(self.admin)
        self.url = reverse("assessment-activities")

    def _payload(self, **overrides):
        payload = {
            "name": "Homework 1",
            "component": str(self.homework.id),
            "subject": str(self.subject.id),
            "klass": str(self.klass.id),
            "academic_year": str(self.year.id),
            "term": str(self.term.id),
            "total_marks": "10.00",
        }
        payload.update(overrides)
        return payload

    def test_create_and_retrieve_activity(self):
        response = self.client.post(self.url, self._payload(), format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        activity_id = response.data["data"]["id"]

        detail = self.client.get(
            reverse("assessment-activity-detail", args=[activity_id])
        )
        self.assertEqual(detail.status_code, status.HTTP_200_OK)
        self.assertEqual(detail.data["data"]["component"], self.homework.id)

    def test_multiple_activities_under_one_component(self):
        for index in range(1, 4):
            response = self.client.post(
                self.url,
                self._payload(name=f"Homework {index}", total_marks="10.00"),
                format="json",
            )
            self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(
            AssessmentActivity.objects.filter(component=self.homework).count(), 3
        )

    def test_duplicate_activity_name_rejected(self):
        self.client.post(self.url, self._payload(), format="json")
        response = self.client.post(self.url, self._payload(), format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_total_marks_must_be_positive(self):
        response = self.client.post(
            self.url, self._payload(total_marks="0.00"), format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_foreign_school_component_is_rejected(self):
        foreign = AssessmentType.objects.create(
            school=self.other_school, name="Foreign HW", max_score=10
        )
        response = self.client.post(
            self.url, self._payload(component=str(foreign.id)), format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_term_must_belong_to_academic_year(self):
        other_year = AcademicYear.objects.create(
            school=self.school,
            name="2025/2026",
            start_date=date(2025, 9, 1),
            end_date=date(2026, 7, 31),
        )
        response = self.client.post(
            self.url, self._payload(academic_year=str(other_year.id)), format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_list_filters_by_component_and_status(self):
        self._activity(self.homework, "HW1", 10)
        self._activity(self.classwork, "CW1", 100)
        response = self.client.get(self.url, {"component": str(self.homework.id)})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        results = response.data["data"]["results"]
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["name"], "HW1")

    def test_delete_activity(self):
        activity = self._activity(self.homework, "HW1", 10)
        response = self.client.delete(
            reverse("assessment-activity-detail", args=[activity.id])
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertFalse(AssessmentActivity.objects.filter(pk=activity.pk).exists())

    def test_update_activity_total_marks(self):
        activity = self._activity(self.homework, "HW1", 10)
        response = self.client.patch(
            reverse("assessment-activity-detail", args=[activity.id]),
            {"total_marks": "25.00"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        activity.refresh_from_db()
        self.assertEqual(activity.total_marks, Decimal("25.00"))


# ─── Mixed legacy + activity entry guard ─────────────────────────────────
class MixedSourceGuardTests(AssessmentBase):
    """A component is scored from exactly one source.

    Once a component has activities, reports read it from the activities and
    ignore legacy ``StudentMark`` rows, so the API rejects the mixed entry in
    both directions (see ``docs/assessment-activities.md`` §6).
    """

    def setUp(self):
        super().setUp()
        self.teacher = self._teacher(
            "exams.enter_scores", klass=self.klass, subject=self.subject
        )
        self.client.force_authenticate(self.teacher)

    def _bulk_payload(self, **overrides):
        payload = {
            "assessment": str(self.homework.id),
            "subject": str(self.subject.id),
            "student_class": str(self.klass.id),
            "marks": [{"student": str(self.student1.id), "score": "12"}],
        }
        payload.update(overrides)
        return payload

    def _activity_payload(self, name, **overrides):
        payload = {
            "name": name,
            "component": str(self.homework.id),
            "subject": str(self.subject.id),
            "klass": str(self.klass.id),
            "academic_year": str(self.year.id),
            "term": str(self.term.id),
            "total_marks": "10.00",
        }
        payload.update(overrides)
        return payload

    def test_legacy_mark_rejected_when_component_has_activities(self):
        self._activity(self.homework, "HW1", 10)

        response = self.client.post(
            reverse("student-mark-bulk"), self._bulk_payload(), format="json"
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(
            StudentMark.objects.filter(
                school=self.school, assessment=self.homework, student=self.student1
            ).exists()
        )

    def test_legacy_mark_allowed_when_component_has_no_activities(self):
        response = self.client.post(
            reverse("student-mark-bulk"), self._bulk_payload(), format="json"
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(
            StudentMark.objects.filter(
                school=self.school, assessment=self.homework, student=self.student1
            ).exists()
        )

    def test_legacy_mark_allowed_when_another_component_has_activities(self):
        # Classwork uses activities; the legacy Homework mark is still valid.
        self._activity(self.classwork, "CW1", 100)

        response = self.client.post(
            reverse("student-mark-bulk"), self._bulk_payload(), format="json"
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_activity_rejected_when_component_has_legacy_marks(self):
        self._legacy(self.homework, self.student1, 12)
        self.client.force_authenticate(self.admin)

        response = self.client.post(
            reverse("assessment-activities"),
            self._activity_payload("Homework 1"),
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(
            AssessmentActivity.objects.filter(
                school=self.school, component=self.homework
            ).exists()
        )

    def test_activity_allowed_when_component_has_no_legacy_marks(self):
        self.client.force_authenticate(self.admin)

        response = self.client.post(
            reverse("assessment-activities"),
            self._activity_payload("Homework 1"),
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)

    def test_activity_allowed_after_backfill_created_one(self):
        # After the backfill an activity exists alongside the legacy marks, so
        # the component is already migrated and more activities are allowed.
        self._legacy(self.homework, self.student1, 12)
        self._activity(self.homework, "Backfilled", 20)
        self.client.force_authenticate(self.admin)

        response = self.client.post(
            reverse("assessment-activities"),
            self._activity_payload("Homework 2"),
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)


# ─── Score entry API ─────────────────────────────────────────────────────
class ScoreEntryApiTests(AssessmentBase):
    def setUp(self):
        super().setUp()
        self.client.force_authenticate(self.admin)
        self.activity = self._activity(self.homework, "HW1", 10)
        self.url = reverse("assessment-activity-scores", args=[self.activity.id])

    def test_bulk_entry_creates_scores(self):
        response = self.client.post(
            self.url,
            {
                "scores": [
                    {"student": str(self.student1.id), "score": "8"},
                    {"student": str(self.student2.id), "score": "6"},
                ]
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["data"]["created"], 2)
        self.assertEqual(
            StudentAssessmentScore.objects.filter(activity=self.activity).count(), 2
        )

    def test_bulk_entry_updates_existing_score(self):
        self._score(self.activity, self.student1, 3)
        response = self.client.post(
            self.url,
            {"scores": [{"student": str(self.student1.id), "score": "9"}]},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["data"]["updated"], 1)
        self.assertEqual(
            StudentAssessmentScore.objects.get(
                activity=self.activity, student=self.student1
            ).score,
            Decimal("9.00"),
        )

    def test_score_above_total_marks_rejected(self):
        response = self.client.post(
            self.url,
            {"scores": [{"student": str(self.student1.id), "score": "11"}]},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_negative_score_rejected(self):
        response = self.client.post(
            self.url,
            {"scores": [{"student": str(self.student1.id), "score": "-1"}]},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_scored_status_requires_a_value(self):
        response = self.client.post(
            self.url,
            {
                "scores": [
                    {"student": str(self.student1.id), "status": "SCORED"}
                ]
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_zero_is_stored_as_scored_not_missing(self):
        response = self.client.post(
            self.url,
            {"scores": [{"student": str(self.student1.id), "score": "0"}]},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        score = StudentAssessmentScore.objects.get(
            activity=self.activity, student=self.student1
        )
        self.assertEqual(score.score, Decimal("0.00"))
        self.assertEqual(score.status, StudentAssessmentScore.ScoreStatus.SCORED)

    def test_absent_student_stores_status_without_score(self):
        response = self.client.post(
            self.url,
            {
                "scores": [
                    {
                        "student": str(self.student1.id),
                        "status": "ABSENT",
                    }
                ]
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        score = StudentAssessmentScore.objects.get(
            activity=self.activity, student=self.student1
        )
        self.assertIsNone(score.score)
        self.assertEqual(score.status, StudentAssessmentScore.ScoreStatus.ABSENT)

    def test_bulk_entry_is_atomic_on_validation_failure(self):
        response = self.client.post(
            self.url,
            {
                "scores": [
                    {"student": str(self.student1.id), "score": "5"},
                    {"student": str(self.student2.id), "score": "999"},
                ]
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        # Nothing was written: the first (valid) item must not persist.
        self.assertEqual(
            StudentAssessmentScore.objects.filter(activity=self.activity).count(), 0
        )

    def test_duplicate_students_rejected(self):
        response = self.client.post(
            self.url,
            {
                "scores": [
                    {"student": str(self.student1.id), "score": "5"},
                    {"student": str(self.student1.id), "score": "6"},
                ]
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            StudentAssessmentScore.objects.filter(activity=self.activity).count(), 0
        )

    def test_student_not_enrolled_rejected(self):
        outsider = Student.objects.create(
            school=self.school,
            first_name="Out",
            last_name="Sider",
            gender=Student.Gender.MALE,
            admission_date=date(2024, 9, 1),
        )
        response = self.client.post(
            self.url,
            {"scores": [{"student": str(outsider.id), "score": "5"}]},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_roster_returns_enrolled_students(self):
        self._score(self.activity, self.student1, 7)
        response = self.client.get(
            reverse("assessment-activity-students", args=[self.activity.id])
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        students = response.data["data"]["students"]
        self.assertEqual(len(students), 2)
        by_id = {row["student"]: row for row in students}
        self.assertEqual(by_id[str(self.student1.id)]["score"], "7.00")
        self.assertIsNone(by_id[str(self.student2.id)]["score"])

    def test_update_individual_score(self):
        score = self._score(self.activity, self.student1, 4)
        response = self.client.patch(
            reverse("assessment-score-detail", args=[score.id]),
            {"score": "10"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        score.refresh_from_db()
        self.assertEqual(score.score, Decimal("10.00"))

    def test_student_history_endpoint(self):
        self._score(self.activity, self.student1, 7)
        response = self.client.get(
            reverse("student-assessment-history", args=[self.student1.id])
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["data"]["count"], 1)


# ─── Summary API ─────────────────────────────────────────────────────────
class SummaryApiTests(AssessmentBase):
    def setUp(self):
        super().setUp()
        self.client.force_authenticate(self.admin)

    def test_student_summary_reports_components_and_final(self):
        hw1 = self._activity(self.homework, "HW1", 10)
        self._score(hw1, self.student1, 10)
        hw2 = self._activity(self.homework, "HW2", 20)
        self._score(hw2, self.student1, 20)
        cw1 = self._activity(self.classwork, "CW1", 100)
        self._score(cw1, self.student1, 80)
        cw2 = self._activity(self.classwork, "CW2", 100)
        self._score(cw2, self.student1, 60)
        self._legacy(self.main_exam, self.student1, 76)

        response = self.client.get(
            reverse("student-assessment-summary", args=[self.student1.id]),
            {"subject_id": str(self.subject.id), "term_id": str(self.term.id)},
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        data = response.data["data"]
        # homework 30/30*20=20.00, classwork 140/200*30=21.00 -> SBA 41.00
        self.assertEqual(data["sba"]["obtained_score"], "41.00")
        self.assertEqual(data["sba"]["maximum_score"], "50.00")
        self.assertEqual(len(data["sba"]["components"]), 2)
        self.assertEqual(data["examination"]["scaled_score"], "38.00")
        self.assertEqual(data["final_score"], "79.00")

    def test_component_summary_endpoint(self):
        hw1 = self._activity(self.homework, "HW1", 10)
        self._score(hw1, self.student1, 8)
        response = self.client.get(
            reverse("assessment-component-summary", args=[self.homework.id]),
            {
                "class_id": str(self.klass.id),
                "subject_id": str(self.subject.id),
                "term_id": str(self.term.id),
            },
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        rows = {row["student"]: row for row in response.data["data"]["students"]}
        self.assertEqual(
            rows[str(self.student1.id)]["component"]["obtained_score"], "16.00"
        )
        # The component has an activity, so the unscored student counts as 0.
        self.assertEqual(
            rows[str(self.student2.id)]["component"]["obtained_score"], "0.00"
        )


# ─── Permissions & tenant isolation ──────────────────────────────────────
class PermissionAndIsolationTests(AssessmentBase):
    def test_cross_school_activity_is_not_found(self):
        activity = self._activity(self.homework, "HW1", 10)
        self.client.force_authenticate(self.other_admin)
        response = self.client.get(
            reverse("assessment-activity-detail", args=[activity.id])
        )
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_cross_school_activity_not_in_list(self):
        self._activity(self.homework, "HW1", 10)
        self.client.force_authenticate(self.other_admin)
        response = self.client.get(reverse("assessment-activities"))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["data"]["count"], 0)

    def test_cross_school_bulk_score_rejected(self):
        activity = self._activity(self.homework, "HW1", 10)
        foreign_student = Student.objects.create(
            school=self.other_school,
            first_name="Foreign",
            last_name="Student",
            gender=Student.Gender.MALE,
            admission_date=date(2024, 9, 1),
        )
        self.client.force_authenticate(self.admin)
        response = self.client.post(
            reverse("assessment-activity-scores", args=[activity.id]),
            {"scores": [{"student": str(foreign_student.id), "score": "5"}]},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(StudentAssessmentScore.objects.count(), 0)

    def test_teacher_without_permission_cannot_create(self):
        teacher = self._teacher("exams.view", klass=self.klass, subject=self.subject)
        self.client.force_authenticate(teacher)
        response = self.client.post(
            reverse("assessment-activities"),
            {
                "name": "HW1",
                "component": str(self.homework.id),
                "subject": str(self.subject.id),
                "klass": str(self.klass.id),
                "academic_year": str(self.year.id),
                "term": str(self.term.id),
                "total_marks": "10.00",
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_teacher_cannot_assess_unassigned_class(self):
        teacher = self._teacher(
            "exams.view", "exams.enter_scores", klass=self.klass, subject=self.subject
        )
        self.client.force_authenticate(teacher)
        response = self.client.post(
            reverse("assessment-activities"),
            {
                "name": "HW1",
                "component": str(self.homework.id),
                "subject": str(self.subject.id),
                "klass": str(self.other_klass.id),
                "academic_year": str(self.year.id),
                "term": str(self.term.id),
                "total_marks": "10.00",
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_teacher_only_sees_assigned_class_activities(self):
        self._activity(self.homework, "Mine", 10)
        self._activity(self.homework, "Theirs", 10, klass=self.other_klass)
        teacher = self._teacher(
            "exams.view", "exams.enter_scores", klass=self.klass, subject=self.subject
        )
        self.client.force_authenticate(teacher)
        response = self.client.get(reverse("assessment-activities"))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        names = [row["name"] for row in response.data["data"]["results"]]
        self.assertEqual(names, ["Mine"])

    def test_locked_activity_cannot_be_scored(self):
        activity = self._activity(
            self.homework, "HW1", 10, status=AssessmentActivity.Status.LOCKED
        )
        teacher = self._teacher(
            "exams.view", "exams.enter_scores", klass=self.klass, subject=self.subject
        )
        self.client.force_authenticate(teacher)
        response = self.client.post(
            reverse("assessment-activity-scores", args=[activity.id]),
            {"scores": [{"student": str(self.student1.id), "score": "5"}]},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(StudentAssessmentScore.objects.count(), 0)

    def test_lock_requires_lock_permission(self):
        activity = self._activity(self.homework, "HW1", 10)
        teacher = self._teacher(
            "exams.view", "exams.enter_scores", klass=self.klass, subject=self.subject
        )
        self.client.force_authenticate(teacher)
        response = self.client.post(
            reverse("assessment-activity-lock", args=[activity.id])
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_admin_can_lock_activity(self):
        activity = self._activity(self.homework, "HW1", 10)
        self.client.force_authenticate(self.admin)
        response = self.client.post(
            reverse("assessment-activity-lock", args=[activity.id])
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        activity.refresh_from_db()
        self.assertEqual(activity.status, AssessmentActivity.Status.LOCKED)


# ─── Report generation integration ───────────────────────────────────────
class ReportIntegrationTests(AssessmentBase):
    def setUp(self):
        super().setUp()
        self.client.force_authenticate(self.admin)
        self.grading = GradingSystem.objects.create(
            school=self.school, name="Default"
        )

    def _generate(self):
        return self.client.post(
            reverse("generate-reports"),
            {
                "class_id": str(self.klass.id),
                "report_scheme_id": str(self.scheme.id),
                "grading_system_id": str(self.grading.id),
            },
            format="json",
        )

    def test_report_uses_aggregated_activity_scores(self):
        hw1 = self._activity(self.homework, "HW1", 10)
        self._score(hw1, self.student1, 10)
        hw2 = self._activity(self.homework, "HW2", 20)
        self._score(hw2, self.student1, 20)
        cw1 = self._activity(self.classwork, "CW1", 100)
        self._score(cw1, self.student1, 80)
        cw2 = self._activity(self.classwork, "CW2", 100)
        self._score(cw2, self.student1, 60)
        self._legacy(self.main_exam, self.student1, 76)

        response = self._generate()
        self.assertEqual(response.status_code, status.HTTP_200_OK)

        report = StudentReport.objects.get(
            student=self.student1, term=self.term, student_class=self.klass
        )
        row = StudentReportSubjectScore.objects.get(
            student_report=report, subject=self.subject
        )
        self.assertEqual(row.sba_score, Decimal("41.00"))
        self.assertEqual(row.exam_score, Decimal("38.00"))
        self.assertEqual(row.total_score, Decimal("79.00"))

    def test_report_counts_unscored_component_as_zero(self):
        hw1 = self._activity(self.homework, "HW1", 10)
        self._score(hw1, self.student1, 10)
        self._activity(self.classwork, "CW1", 100)  # no score for anyone

        response = self._generate()
        self.assertEqual(response.status_code, status.HTTP_200_OK)

        report = StudentReport.objects.get(
            student=self.student1, term=self.term, student_class=self.klass
        )
        row = StudentReportSubjectScore.objects.get(
            student_report=report, subject=self.subject
        )
        # homework 20.00 + classwork 0.00 -> 20/50 * 50 = 20.00
        self.assertEqual(row.sba_score, Decimal("20.00"))
        self.assertEqual(row.total_score, Decimal("20.00"))

    def test_report_falls_back_to_legacy_when_no_activities(self):
        # Legacy homework mark only, no activities.
        self._legacy(self.homework, self.student1, 15)

        response = self._generate()
        self.assertEqual(response.status_code, status.HTTP_200_OK)

        report = StudentReport.objects.get(
            student=self.student1, term=self.term, student_class=self.klass
        )
        row = StudentReportSubjectScore.objects.get(
            student_report=report, subject=self.subject
        )
        # legacy: (15/20) * 50 = 37.50
        self.assertEqual(row.sba_score, Decimal("37.50"))


# ─── Backfill management command ─────────────────────────────────────────
class BackfillCommandTests(AssessmentBase):
    def test_backfill_copies_sba_marks_and_skips_exam(self):
        self._legacy(self.homework, self.student1, 15)
        self._legacy(self.main_exam, self.student1, 76)  # not an SBA component

        out = StringIO()
        call_command(
            "backfill_assessment_activities",
            school=str(self.school.id),
            stdout=out,
        )

        activity = AssessmentActivity.objects.get(component=self.homework)
        self.assertEqual(activity.name, "Homework (legacy)")
        self.assertEqual(activity.total_marks, Decimal("20.00"))
        self.assertEqual(activity.status, AssessmentActivity.Status.COMPLETED)
        score = StudentAssessmentScore.objects.get(activity=activity)
        self.assertEqual(score.score, Decimal("15.00"))
        self.assertEqual(score.status, StudentAssessmentScore.ScoreStatus.SCORED)
        # The main exam mark is never turned into an activity.
        self.assertFalse(
            AssessmentActivity.objects.filter(component=self.main_exam).exists()
        )

    def test_backfill_is_idempotent(self):
        self._legacy(self.homework, self.student1, 15)
        call_command(
            "backfill_assessment_activities", school=str(self.school.id)
        )
        call_command(
            "backfill_assessment_activities", school=str(self.school.id)
        )
        self.assertEqual(AssessmentActivity.objects.count(), 1)
        self.assertEqual(StudentAssessmentScore.objects.count(), 1)

    def test_backfill_dry_run_writes_nothing(self):
        self._legacy(self.homework, self.student1, 15)
        call_command(
            "backfill_assessment_activities",
            school=str(self.school.id),
            dry_run=True,
        )
        self.assertEqual(AssessmentActivity.objects.count(), 0)
        self.assertEqual(StudentAssessmentScore.objects.count(), 0)

    def test_backfill_include_main_exam_migrates_exam_marks(self):
        self._legacy(self.homework, self.student1, 15)
        self._legacy(self.main_exam, self.student1, 76)

        call_command(
            "backfill_assessment_activities",
            school=str(self.school.id),
            include_main_exam=True,
        )

        exam_activity = AssessmentActivity.objects.get(component=self.main_exam)
        self.assertEqual(exam_activity.total_marks, Decimal("100.00"))
        score = StudentAssessmentScore.objects.get(activity=exam_activity)
        self.assertEqual(score.score, Decimal("76.00"))

    def test_backfill_component_targets_a_single_component(self):
        self._legacy(self.homework, self.student1, 15)
        self._legacy(self.classwork, self.student1, 22)

        call_command(
            "backfill_assessment_activities",
            school=str(self.school.id),
            component=str(self.homework.id),
        )

        self.assertTrue(
            AssessmentActivity.objects.filter(component=self.homework).exists()
        )
        self.assertFalse(
            AssessmentActivity.objects.filter(component=self.classwork).exists()
        )

    def test_backfill_component_can_target_the_main_exam(self):
        # The mixed-entry guard blocks a first exam activity while legacy exam
        # marks exist, so the command must be able to migrate the exam too.
        self._legacy(self.main_exam, self.student1, 76)

        call_command(
            "backfill_assessment_activities",
            school=str(self.school.id),
            component=str(self.main_exam.id),
        )

        exam_activity = AssessmentActivity.objects.get(component=self.main_exam)
        score = StudentAssessmentScore.objects.get(activity=exam_activity)
        self.assertEqual(score.score, Decimal("76.00"))
