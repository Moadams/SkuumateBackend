from decimal import Decimal
from collections import defaultdict

from academics.utils import grade_for_score


class ScoreEngine:

    @staticmethod
    def compute(*, students, marks, report_scheme, grade_scales, subject_ids=None):
        qs, sba_ids, exam_id = marks
        
        mark_map = defaultdict(lambda: defaultdict(lambda: {"sba": [], "exam": None}))

        for m in qs:
            bucket = mark_map[m.student_id][m.subject_id]
            
            if m.assessment_id == exam_id:
                bucket["exam"] = m.score
            elif m.assessment_id in sba_ids:
                if m.score is not None:
                    bucket["sba"].append({
                        "score":m.score,
                        "out_of":m.assessment.max_score
                        })

        sba_weight = Decimal(report_scheme.sba_scaling) / 100
        exam_weight = Decimal(report_scheme.exam_scaling) / 100
        TWO = Decimal("0.01")

        # When subject_ids is provided (class-assigned subjects), only those
        # subjects contribute to the report. This prevents marks from
        # non-assigned subjects from being included.
        allowed_subject_ids = (
            set(subject_ids) if subject_ids is not None else None
        )

        result = {}

        for student in students:
            subj_map = mark_map.get(student.id, {})

            rows = []
            total = Decimal("0")

            if allowed_subject_ids is None:
                subject_ids_for_student = list(subj_map.keys())
            else:
                # Preserve existing behavior: only subjects with marks produce
                # rows, but restricted to subjects assigned to the class.
                subject_ids_for_student = [
                    subject_id
                    for subject_id in subj_map.keys()
                    if subject_id in allowed_subject_ids
                ]

            for subject_id in subject_ids_for_student:
                scores = subj_map[subject_id]
                sba_obtained = sum(
                    item['score'] for item in scores["sba"]
                )
                sba_total = sum(
                    item["out_of"] for item in scores["sba"]
                )
                if sba_total:
                    sba_percentage = (
                        Decimal(sba_obtained) / Decimal(sba_total)
                    ) * Decimal("100")
                else:
                    sba_percentage = Decimal("0")

                sba_scaled = (
                    sba_percentage * sba_weight
                ).quantize(TWO)
                
                exam = scores["exam"] if scores["exam"] is not None else Decimal("0")

                exam_scaled = (exam * exam_weight).quantize(TWO)

                final = (sba_scaled + exam_scaled).quantize(TWO)

                rows.append({
                    "subject_id": subject_id,
                    "sba_score": sba_scaled,
                    "exam_score": exam_scaled,
                    "total_score": final,
                    "grade": ScoreEngine._grade(final, grade_scales),
                })

                total += final

            result[student.id] = {
                "rows": rows,
                "overall": (total / len(rows)).quantize(TWO) if rows else Decimal("0"),
            }

        return result

    @staticmethod
    def _grade(score, scales):
        grade = grade_for_score(score, scales)
        return grade.grade if grade else ""