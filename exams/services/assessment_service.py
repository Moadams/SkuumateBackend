"""Business rules for assessment activities and student scores.

Views stay thin: they resolve tenant objects, call these classmethods and
shape the response. All multi-row writes are atomic and validate every row
before writing anything.
"""

from decimal import Decimal, InvalidOperation

from django.db import transaction
from rest_framework.exceptions import PermissionDenied, ValidationError

from academics.models import ClassTeacher, SubjectTeacher
from core.teacher_scope import needs_teacher_scope
from exams.models import (
    AssessmentActivity,
    AssessmentType,
    StudentAssessmentScore,
)
from students.models import Enrollment


def _decimal(value, *, field="score"):
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValidationError({field: "Enter a valid number."})


class AssessmentService:

    # ------------------------------------------------------------------ #
    # Teacher access                                                      #
    # ------------------------------------------------------------------ #
    @staticmethod
    def assigned_class_ids(user):
        """Class ids a scoped teacher may assess, or ``None`` when unscoped.

        Uses only fields that exist on ``SubjectTeacher``/``ClassTeacher``
        (there is no academic-year column on ``SubjectTeacher``).
        """
        if not needs_teacher_scope(user):
            return None
        profile = getattr(user, "staff_profile", None)
        if profile is None:
            return set()

        ids = set(
            SubjectTeacher.objects.filter(
                school_id=user.school_id, teacher=profile, is_active=True
            ).values_list("klass_id", flat=True)
        )
        ids.update(
            ClassTeacher.objects.filter(
                school_id=user.school_id, teacher=profile, is_active=True
            ).values_list("klass_id", flat=True)
        )
        return ids

    @staticmethod
    def ensure_teacher_access(user, klass, subject):
        """Scoped teachers may only assess classes/subjects they are assigned."""
        if not needs_teacher_scope(user):
            return
        profile = getattr(user, "staff_profile", None)
        if profile is None:
            raise PermissionDenied("You are not assigned to this class or subject.")

        subject_assigned = SubjectTeacher.objects.filter(
            school_id=user.school_id,
            teacher=profile,
            klass=klass,
            subject=subject,
            is_active=True,
        ).exists()
        class_assigned = ClassTeacher.objects.filter(
            school_id=user.school_id,
            teacher=profile,
            klass=klass,
            is_active=True,
        ).exists()
        if not (subject_assigned or class_assigned):
            raise PermissionDenied("You are not assigned to this class or subject.")

    @staticmethod
    def _may_override_lock(user):
        from core.permissions import effective_keys

        keys = effective_keys(user)
        return user.role == "admin" or "school.manage" in keys or "exams.manage" in keys

    # ------------------------------------------------------------------ #
    # Activities                                                          #
    # ------------------------------------------------------------------ #
    @classmethod
    def create_activity(
        cls,
        *,
        school,
        actor,
        component,
        name,
        subject,
        klass,
        academic_year,
        term,
        total_marks,
        description="",
        assessment_date=None,
        due_date=None,
        status=AssessmentActivity.Status.DRAFT,
    ):
        name = (name or "").strip()
        cls._validate_activity(
            school=school,
            name=name,
            component=component,
            subject=subject,
            klass=klass,
            academic_year=academic_year,
            term=term,
            total_marks=total_marks,
            assessment_date=assessment_date,
            due_date=due_date,
        )
        cls.ensure_teacher_access(actor, klass, subject)

        return AssessmentActivity.objects.create(
            school=school,
            component=component,
            name=name,
            description=description or "",
            subject=subject,
            klass=klass,
            academic_year=academic_year,
            term=term,
            total_marks=total_marks,
            assessment_date=assessment_date,
            due_date=due_date,
            created_by=getattr(actor, "staff_profile", None),
            status=status,
        )

    @classmethod
    def update_activity(cls, *, activity, actor, **changes):
        if activity.is_locked and not cls._may_override_lock(actor):
            raise PermissionDenied(
                "This assessment is completed or locked and cannot be modified."
            )

        subject = changes.get("subject", activity.subject)
        klass = changes.get("klass", activity.klass)
        cls.ensure_teacher_access(actor, klass, subject)

        component = changes.get("component", activity.component)
        academic_year = changes.get("academic_year", activity.academic_year)
        term = changes.get("term", activity.term)
        total_marks = changes.get("total_marks", activity.total_marks)
        assessment_date = changes.get("assessment_date", activity.assessment_date)
        due_date = changes.get("due_date", activity.due_date)
        name = (changes.get("name") or activity.name or "").strip()

        cls._validate_activity(
            school=activity.school,
            name=name,
            component=component,
            subject=subject,
            klass=klass,
            academic_year=academic_year,
            term=term,
            total_marks=total_marks,
            assessment_date=assessment_date,
            due_date=due_date,
            instance=activity,
        )

        for field, value in changes.items():
            if field == "name" and isinstance(value, str):
                value = value.strip()
            setattr(activity, field, value)
        activity.save()
        return activity

    @classmethod
    def delete_activity(cls, *, activity, actor):
        if activity.is_locked and not cls._may_override_lock(actor):
            raise PermissionDenied(
                "This assessment is completed or locked and cannot be deleted."
            )
        cls.ensure_teacher_access(actor, activity.klass, activity.subject)
        activity.delete()

    @classmethod
    def set_status(cls, *, activity, actor, status):
        if status not in AssessmentActivity.Status.values:
            raise ValidationError({"status": "Unknown assessment status."})
        if activity.is_locked and not cls._may_override_lock(actor):
            raise PermissionDenied(
                "This assessment is completed or locked."
            )
        cls.ensure_teacher_access(actor, activity.klass, activity.subject)
        activity.status = status
        activity.save(update_fields=["status", "updated_at"])
        return activity

    @staticmethod
    def _validate_activity(
        *,
        school,
        name,
        component,
        subject,
        klass,
        academic_year,
        term,
        total_marks,
        assessment_date=None,
        due_date=None,
        instance=None,
    ):
        errors = {}
        if not component.is_active:
            errors["component"] = "This assessment component is inactive."
        if component.school_id != getattr(school, "id", None):
            errors["component"] = "Component does not belong to this school."
        if term.academic_year_id != academic_year.id:
            errors["term"] = "Term must belong to the selected academic year."
        if total_marks is None or _decimal(total_marks, field="total_marks") <= 0:
            errors["total_marks"] = "Total marks must be greater than zero."
        if assessment_date and due_date and due_date < assessment_date:
            errors["due_date"] = "Due date cannot be before the assessment date."
        if not name:
            errors["name"] = "Name is required."
        if errors:
            raise ValidationError(errors)

        duplicate = AssessmentActivity.objects.filter(
            school=school,
            component=component,
            subject=subject,
            klass=klass,
            term=term,
            name__iexact=name,
        )
        print("duplicate", duplicate)
        if instance is not None:
            print("instance", instance)
            duplicate = duplicate.exclude(pk=instance.pk)
        if duplicate.exists():
            raise ValidationError(
                {
                    "name": (
                        "An activity with this name already exists for this "
                        "component, subject and term."
                    )
                }
            )

    # ------------------------------------------------------------------ #
    # Scores                                                             #
    # ------------------------------------------------------------------ #
    @classmethod
    def activity_roster(cls, *, activity):
        """Every active student in the activity's class/year with their score."""
        enrollments = (
            Enrollment.objects.filter(
                school=activity.school,
                klass=activity.klass,
                academic_year=activity.academic_year,
                is_active=True,
            )
            .select_related("student")
            .order_by("student__last_name", "student__first_name")
        )
        existing = {
            score.student_id: score
            for score in StudentAssessmentScore.objects.filter(activity=activity)
        }

        roster = []
        for enrollment in enrollments:
            student = enrollment.student
            score = existing.get(student.id)
            roster.append(
                {
                    "student": str(student.id),
                    "name": student.full_name,
                    "student_id": student.student_id,
                    "score": str(score.score) if score and score.score is not None else None,
                    "status": score.status if score else None,
                    "remarks": score.remarks if score else "",
                    "score_id": str(score.id) if score else None,
                }
            )
        return roster

    @classmethod
    @transaction.atomic
    def bulk_upsert_scores(cls, *, activity, actor, items):
        """Create or update scores for many students in one transaction.

        Every item is validated before anything is written, so a partial
        failure leaves the database untouched.
        """
        if activity.is_locked and not cls._may_override_lock(actor):
            raise PermissionDenied(
                "This assessment is completed or locked and cannot be scored."
            )
        cls.ensure_teacher_access(actor, activity.klass, activity.subject)

        student_ids = [item["student"] for item in items]
        if len(student_ids) != len(set(student_ids)):
            raise ValidationError({"scores": "Students must not be repeated."})

        enrolled = set(
            Enrollment.objects.filter(
                school=activity.school,
                klass=activity.klass,
                academic_year=activity.academic_year,
                is_active=True,
                student_id__in=student_ids,
            ).values_list("student_id", flat=True)
        )
        missing = [sid for sid in student_ids if sid not in enrolled]
        if missing:
            raise ValidationError(
                {
                    "scores": (
                        f"{len(missing)} student(s) are not enrolled in "
                        f"{activity.klass.name} for {activity.academic_year.name}."
                    )
                }
            )

        validated = [
            cls._validate_score_item(item, activity) for item in items
        ]

        staff = getattr(actor, "staff_profile", None)
        existing = {
            score.student_id: score
            for score in StudentAssessmentScore.objects.filter(
                activity=activity, student_id__in=student_ids
            )
        }

        to_create, to_update = [], []
        for item, (score_value, status, remarks) in zip(items, validated):
            student_id = item["student"]
            current = existing.get(student_id)
            if current is None:
                to_create.append(
                    StudentAssessmentScore(
                        school=activity.school,
                        activity=activity,
                        student_id=student_id,
                        score=score_value,
                        status=status,
                        remarks=remarks,
                        entered_by=staff,
                        updated_by=staff,
                    )
                )
            else:
                current.score = score_value
                current.status = status
                current.remarks = remarks
                current.updated_by = staff
                to_update.append(current)

        if to_create:
            StudentAssessmentScore.objects.bulk_create(to_create)
        if to_update:
            StudentAssessmentScore.objects.bulk_update(
                to_update, ["score", "status", "remarks", "updated_by", "updated_at"]
            )

        return {"created": len(to_create), "updated": len(to_update)}

    @classmethod
    def update_score(cls, *, score, actor, score_value=None, status=None, remarks=None):
        activity = score.activity
        if activity.is_locked and not cls._may_override_lock(actor):
            raise PermissionDenied(
                "This assessment is completed or locked and cannot be modified."
            )
        cls.ensure_teacher_access(actor, activity.klass, activity.subject)

        item = {
            "student": score.student_id,
            "score": score_value if score_value is not None else score.score,
            "status": status or score.status,
            "remarks": remarks if remarks is not None else score.remarks,
        }
        value, resolved_status, resolved_remarks = cls._validate_score_item(
            item, activity
        )
        staff = getattr(actor, "staff_profile", None)
        score.score = value
        score.status = resolved_status
        score.remarks = resolved_remarks
        score.updated_by = staff
        score.save()
        return score

    @staticmethod
    def _validate_score_item(item, activity):
        status = item.get("status") or StudentAssessmentScore.ScoreStatus.SCORED
        if status not in StudentAssessmentScore.ScoreStatus.values:
            raise ValidationError(
                {"scores": f"Unknown score status '{status}'."}
            )
        remarks = item.get("remarks") or ""
        raw = item.get("score")

        if status == StudentAssessmentScore.ScoreStatus.SCORED:
            if raw is None or raw == "":
                raise ValidationError(
                    {"scores": "A score is required when status is SCORED."}
                )
            value = _decimal(raw)
            if value < 0:
                raise ValidationError({"scores": "Score cannot be negative."})
            if value > Decimal(activity.total_marks):
                raise ValidationError(
                    {
                        "scores": (
                            f"Score {value} exceeds the activity total of "
                            f"{activity.total_marks}."
                        )
                    }
                )
            return value, status, remarks

        # ABSENT / EXEMPTED / NOT_APPLICABLE never carry a numeric score.
        return None, status, remarks
