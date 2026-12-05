from collections import defaultdict
from decimal import Decimal

TWO_PLACES = Decimal("0.01")


class ScoreEngine:

    @staticmethod
    def compute(*, students, scores, grade_scales):
        """Build per-student, per-subject report rows.

        ``scores`` is ``{(student_id, subject_id): {...}}`` produced by
        :class:`exams.services.assessment_aggregation.AssessmentAggregationService`.
        Each entry carries an already-scaled ``sba_score`` and ``exam_score``;
        this engine only combines them, grades the total and averages the
        student's overall score.
        """
        by_student = defaultdict(dict)
        for (student_id, subject_id), data in scores.items():
            by_student[student_id][subject_id] = data

        result = {}

        for student in students:
            rows = []
            total = Decimal("0")

            for subject_id, data in by_student.get(student.id, {}).items():
                sba = Decimal(data["sba_score"])
                exam = Decimal(data["exam_score"])
                final = (sba + exam).quantize(TWO_PLACES)

                rows.append(
                    {
                        "subject_id": subject_id,
                        "sba_score": sba,
                        "exam_score": exam,
                        "total_score": final,
                        "grade": ScoreEngine._grade(final, grade_scales),
                    }
                )

                total += final

            result[student.id] = {
                "rows": rows,
                "overall": (
                    (total / len(rows)).quantize(TWO_PLACES)
                    if rows
                    else Decimal("0")
                ),
            }

        return result

    @staticmethod
    def _grade(score, scales):
        for s in scales:
            if s.min_score <= score <= s.max_score:
                return s.grade
        return ""
