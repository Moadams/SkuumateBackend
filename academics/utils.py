from decimal import Decimal


def grade_for_score(score, scales):
    """Return the GradeScale covering ``score``, or ``None``.

    ``scales`` is an iterable of GradeScale objects. A band covers
    ``[min_score, next_band.min_score)`` — so a fractional score sitting in
    the gap between two whole-number maxima still resolves — and the highest
    band also includes its own inclusive ``max_score``.

    The matching is entirely in memory. Callers that have already loaded the
    scales (report generation) therefore make no additional database queries.
    """
    score = Decimal(str(score))
    ordered = sorted(scales, key=lambda scale: Decimal(str(scale.min_score)))
    if not ordered:
        return None

    for index, scale in enumerate(ordered):
        lower = Decimal(str(scale.min_score))
        if score < lower:
            return None
        if index + 1 < len(ordered):
            if score < Decimal(str(ordered[index + 1].min_score)):
                return scale
        elif score <= Decimal(str(scale.max_score)):
            return scale
    return None


def resolve_grade(grading_system, score):
    """
    Given a GradingSystem and a numeric score,
    returns the matching GradeScale or None.

    Usage:
        grade = resolve_grade(grading_system, 78.5)
        print(grade.grade)   → "B2"
        print(grade.label)   → "Very Good"

    Exactly one query loads the system's bands; matching happens in memory
    via :func:`grade_for_score`, the same helper report generation uses.
    """
    from academics.models import GradeScale

    return grade_for_score(
        score, GradeScale.objects.filter(grading_system=grading_system)
    )
