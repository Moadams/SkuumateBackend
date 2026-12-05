"""Aggregate assessment activities into component, SBA and exam scores.

Assessment *components* (``AssessmentType``) own many *activities*. Each
component declares a ``max_score``. At report time a student's marks across a
component's activities are summed and converted to the component's
``max_score``; the component scores are summed and converted to the scheme's
``sba_scaling``. The main exam is handled the same way and converted to
``exam_scaling``.

Legacy ``StudentMark`` rows are still honoured: a component with **no
activities** falls back to the student's single legacy mark for that component,
so existing data and published reports keep working.

Rules implemented here:

* Only ``SCORED`` scores with a value contribute; ``ABSENT`` / ``EXEMPTED`` /
  ``NOT_APPLICABLE`` are excluded from the component's denominator.
* A component that has activities but no score for a student counts as **0**
  out of its ``max_score`` (the student is not silently skipped).
* A component with no activities and no legacy mark contributes nothing.
* All arithmetic uses :class:`~decimal.Decimal` with ``ROUND_HALF_UP``.
"""

from collections import defaultdict
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from exams.models import (
    AssessmentActivity,
    StudentAssessmentScore,
    StudentMark,
)

TWO_PLACES = Decimal("0.01")


def quantize(value):
    """Round a Decimal to two places using ROUND_HALF_UP."""
    return Decimal(value).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


@dataclass
class ComponentScore:
    """One component's contribution to a student's SBA for a subject."""

    component_id: object
    component_name: str
    max_score: Decimal
    obtained_score: Decimal
    source: str
    activities_count: int
    scored_activities: int

    def as_dict(self):
        return {
            "component_id": str(self.component_id),
            "name": self.component_name,
            "max_score": str(self.max_score),
            "obtained_score": str(self.obtained_score),
            "source": self.source,
            "activities_count": self.activities_count,
            "scored_activities": self.scored_activities,
        }


class AssessmentAggregationService:
    ACTIVITY = "ACTIVITY"
    LEGACY = "LEGACY"
    NONE = "NONE"

    # ------------------------------------------------------------------ #
    # Public API                                                          #
    # ------------------------------------------------------------------ #
    @classmethod
    def compute_students(
        cls, *, school, klass, term, report_scheme, students, marks_queryset
    ):
        """Compute SBA and exam scores for a whole class.

        Returns ``{(student_id, subject_id): {
            "sba_score", "sba_obtained", "sba_out_of", "sba_maximum",
            "exam_score", "exam", "components"}}``.

        Subject ids are the union of subjects that already have legacy marks
        and subjects that have activities under a scheme component, so
        activity-only subjects still appear on the report.
        """
        student_ids = [student.id for student in students]

        component_ids = list(
            report_scheme.sba_components.values_list("id", flat=True)
        )
        if report_scheme.main_exam_id:
            component_ids.append(report_scheme.main_exam_id)

        subject_ids = set(marks_queryset.values_list("subject_id", flat=True))
        if klass is not None and component_ids:
            subject_ids.update(
                AssessmentActivity.objects.filter(
                    school=school,
                    klass=klass,
                    term=term,
                    component_id__in=component_ids,
                ).values_list("subject_id", flat=True)
            )

        if not subject_ids:
            return {}

        return cls._compute(
            school=school,
            klass=klass,
            term=term,
            report_scheme=report_scheme,
            student_ids=student_ids,
            subject_ids=list(subject_ids),
            marks_queryset=marks_queryset,
        )

    @classmethod
    def build_student_summary(
        cls, *, school, klass, student, subject, term, report_scheme
    ):
        """SBA / exam breakdown for one student, subject and term."""
        marks_queryset = (
            StudentMark.objects.filter(
                school=school,
                student=student,
                subject=subject,
                term=term,
                student_class=klass,
            )
            if klass is not None
            else StudentMark.objects.none()
        )

        computed = cls._compute(
            school=school,
            klass=klass,
            term=term,
            report_scheme=report_scheme,
            student_ids=[student.id],
            subject_ids=[subject.id],
            marks_queryset=marks_queryset,
        )
        data = computed[(student.id, subject.id)]

        return {
            "student": str(student.id),
            "student_name": student.full_name,
            "subject": str(subject.id),
            "subject_name": subject.name,
            "term": str(term.id),
            "term_name": term.get_name_display(),
            "sba": {
                "obtained_score": str(data["sba_score"]),
                "maximum_score": str(data["sba_maximum"]),
                "raw_score": str(data["sba_obtained"]),
                "raw_maximum": str(data["sba_out_of"]),
                "components": [
                    component.as_dict() for component in data["components"]
                ],
            },
            "examination": {
                "obtained_score": (
                    str(data["exam"]["obtained_score"])
                    if data["exam"]["obtained_score"] is not None
                    else None
                ),
                "maximum_score": str(data["exam"]["maximum_score"]),
                "scaled_score": str(data["exam"]["scaled_score"]),
            },
            "final_score": str(
                quantize(data["sba_score"] + data["exam_score"])
            ),
        }

    @classmethod
    def component_scores(cls, *, school, klass, term, component, subject, student_ids):
        """One component's score for every student in a class/subject.

        Returns ``{student_id: ComponentScore | None}``; ``None`` when the
        component has no activities and no legacy mark for that student.
        """
        student_ids = list(student_ids)
        max_score = Decimal(component.max_score or 0)

        activities = list(
            AssessmentActivity.objects.filter(
                school=school,
                klass=klass,
                term=term,
                subject=subject,
                component=component,
            ).values("id", "total_marks")
        )
        activity_ids = [activity["id"] for activity in activities]
        score_rows = (
            StudentAssessmentScore.objects.filter(
                school=school,
                activity_id__in=activity_ids,
                student_id__in=student_ids,
            ).values("activity_id", "student_id", "score", "status")
            if activity_ids
            else []
        )
        score_lookup = cls._score_lookup(score_rows)

        legacy = {
            mark.student_id: mark.score
            for mark in StudentMark.objects.filter(
                school=school,
                student_id__in=student_ids,
                subject=subject,
                term=term,
                student_class=klass,
                assessment=component,
                score__isnull=False,
            )
        }

        results = {}
        for student_id in student_ids:
            if activities:
                obtained, scored_total, scored_count = cls._sum_activities(
                    rows=activities,
                    student_id=student_id,
                    score_lookup=score_lookup,
                )
                ratio = (
                    obtained / scored_total if scored_total > 0 else Decimal("0")
                )
                results[student_id] = ComponentScore(
                    component_id=component.id,
                    component_name=component.name,
                    max_score=max_score,
                    obtained_score=quantize(ratio * max_score),
                    source=cls.ACTIVITY,
                    activities_count=len(activities),
                    scored_activities=scored_count,
                )
            elif student_id in legacy:
                results[student_id] = ComponentScore(
                    component_id=component.id,
                    component_name=component.name,
                    max_score=max_score,
                    obtained_score=quantize(legacy[student_id]),
                    source=cls.LEGACY,
                    activities_count=0,
                    scored_activities=0,
                )
            else:
                results[student_id] = None
        return results

    # ------------------------------------------------------------------ #
    # Internals                                                           #
    # ------------------------------------------------------------------ #
    @classmethod
    def _compute(
        cls,
        *,
        school,
        klass,
        term,
        report_scheme,
        student_ids,
        subject_ids,
        marks_queryset,
    ):
        components = list(report_scheme.sba_components.all())
        main_exam = report_scheme.main_exam
        sba_scaling = Decimal(report_scheme.sba_scaling or 0)
        exam_scaling = Decimal(report_scheme.exam_scaling or 0)

        activity_component_ids = {component.id for component in components}
        if main_exam is not None:
            activity_component_ids.add(main_exam.id)

        activities = []
        if klass is not None and activity_component_ids:
            activities = list(
                AssessmentActivity.objects.filter(
                    school=school,
                    klass=klass,
                    term=term,
                    subject_id__in=subject_ids,
                    component_id__in=activity_component_ids,
                ).values("id", "component_id", "subject_id", "total_marks")
            )

        activity_ids = [activity["id"] for activity in activities]
        score_rows = (
            StudentAssessmentScore.objects.filter(
                school=school,
                activity_id__in=activity_ids,
                student_id__in=student_ids,
            ).values("activity_id", "student_id", "score", "status")
            if activity_ids
            else []
        )
        score_lookup = cls._score_lookup(score_rows)

        activities_by = defaultdict(list)
        for activity in activities:
            activities_by[
                (activity["subject_id"], activity["component_id"])
            ].append(activity)

        legacy = {}
        for mark in marks_queryset:
            if mark.score is not None:
                legacy[(mark.student_id, mark.subject_id, mark.assessment_id)] = (
                    mark.score
                )

        results = {}
        for student_id in student_ids:
            for subject_id in subject_ids:
                component_scores = []
                sba_obtained = Decimal("0")
                sba_out_of = Decimal("0")

                for component in components:
                    max_score = Decimal(component.max_score or 0)
                    rows = activities_by.get((subject_id, component.id), [])

                    if rows:
                        obtained, scored_total, scored_count = cls._sum_activities(
                            rows=rows,
                            student_id=student_id,
                            score_lookup=score_lookup,
                        )
                        ratio = (
                            obtained / scored_total
                            if scored_total > 0
                            else Decimal("0")
                        )
                        component_score = quantize(ratio * max_score)
                        component_scores.append(
                            ComponentScore(
                                component_id=component.id,
                                component_name=component.name,
                                max_score=max_score,
                                obtained_score=component_score,
                                source=cls.ACTIVITY,
                                activities_count=len(rows),
                                scored_activities=scored_count,
                            )
                        )
                        sba_obtained += component_score
                        sba_out_of += max_score
                        continue

                    mark = legacy.get((student_id, subject_id, component.id))
                    if mark is None:
                        continue
                    component_score = quantize(mark)
                    component_scores.append(
                        ComponentScore(
                            component_id=component.id,
                            component_name=component.name,
                            max_score=max_score,
                            obtained_score=component_score,
                            source=cls.LEGACY,
                            activities_count=0,
                            scored_activities=0,
                        )
                    )
                    sba_obtained += component_score
                    sba_out_of += max_score

                sba_score = (
                    quantize(sba_obtained / sba_out_of * sba_scaling)
                    if sba_out_of > 0
                    else Decimal("0.00")
                )

                exam = cls._exam(
                    subject_id=subject_id,
                    student_id=student_id,
                    main_exam=main_exam,
                    exam_scaling=exam_scaling,
                    activities_by=activities_by,
                    score_lookup=score_lookup,
                    legacy=legacy,
                )

                results[(student_id, subject_id)] = {
                    "sba_score": sba_score,
                    "sba_obtained": quantize(sba_obtained),
                    "sba_out_of": quantize(sba_out_of),
                    "sba_maximum": quantize(sba_scaling),
                    "exam_score": exam["scaled_score"],
                    "exam": exam,
                    "components": component_scores,
                }

        return results

    @classmethod
    def _exam(
        cls,
        *,
        subject_id,
        student_id,
        main_exam,
        exam_scaling,
        activities_by,
        score_lookup,
        legacy,
    ):
        """The main exam's raw and scaled score for one student/subject."""
        if main_exam is None:
            return {
                "obtained_score": None,
                "maximum_score": Decimal("0.00"),
                "scaled_score": Decimal("0.00"),
                "source": cls.NONE,
            }

        max_score = Decimal(main_exam.max_score or 0)
        rows = activities_by.get((subject_id, main_exam.id), [])

        if rows:
            obtained, scored_total, _ = cls._sum_activities(
                rows=rows, student_id=student_id, score_lookup=score_lookup
            )
            ratio = obtained / scored_total if scored_total > 0 else Decimal("0")
            return {
                "obtained_score": quantize(ratio * max_score),
                "maximum_score": quantize(max_score),
                "scaled_score": quantize(ratio * exam_scaling),
                "source": cls.ACTIVITY,
            }

        mark = legacy.get((student_id, subject_id, main_exam.id))
        if mark is not None:
            ratio = Decimal(mark) / max_score if max_score > 0 else Decimal("0")
            return {
                "obtained_score": quantize(mark),
                "maximum_score": quantize(max_score),
                "scaled_score": quantize(ratio * exam_scaling),
                "source": cls.LEGACY,
            }

        return {
            "obtained_score": None,
            "maximum_score": quantize(max_score),
            "scaled_score": Decimal("0.00"),
            "source": cls.NONE,
        }

    @staticmethod
    def _score_lookup(score_rows):
        """Map ``(student_id, activity_id)`` to a valid Decimal score."""
        return {
            (row["student_id"], row["activity_id"]): row["score"]
            for row in score_rows
            if row["status"] == StudentAssessmentScore.ScoreStatus.SCORED
            and row["score"] is not None
        }

    @staticmethod
    def _sum_activities(*, rows, student_id, score_lookup):
        """Sum a student's scored marks and the total of those activities."""
        obtained = Decimal("0")
        scored_total = Decimal("0")
        scored_count = 0
        for activity in rows:
            score = score_lookup.get((student_id, activity["id"]))
            if score is None:
                continue
            obtained += Decimal(score)
            scored_total += Decimal(activity["total_marks"])
            scored_count += 1
        return obtained, scored_total, scored_count
