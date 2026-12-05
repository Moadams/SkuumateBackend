"""One-off backfill of the activity-based assessment tables from legacy marks.

Legacy schools recorded a single SBA mark per component per subject/term in
``exams.StudentMark``. The activity architecture stores many activities per
component. This command *copies* (never deletes) legacy SBA marks into a single
``AssessmentActivity`` per component/subject/class/term plus one
``StudentAssessmentScore`` per student, so teachers can start using the new
score-entry screens without losing the history.

Safety properties:

* It is **opt-in and idempotent** — ``get_or_create`` on the activity and
  ``update_or_create`` on each score mean re-running changes nothing new.
* It never touches ``StudentMark`` (the legacy rows stay authoritative).
* Each backfilled activity is created with ``total_marks`` equal to the
  component's ``max_score``, so the aggregated activity score equals the
  legacy mark. Reports read the activity when a component has one and fall
  back to the legacy ``StudentMark`` when it does not.
* Use ``--dry-run`` first to see what would be written.

By default only components that feed a scheme's SBA are backfilled. Pass
``--include-main-exam`` to also migrate the schemes' main-exam components, or
``--component <uuid>`` to migrate exactly one component (SBA or main exam) —
useful to unblock a single component that the mixed-entry guard is rejecting.
"""

from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from exams.models import (
    AssessmentActivity,
    ReportScheme,
    StudentAssessmentScore,
    StudentMark,
)
from schools.models import School


class Command(BaseCommand):
    help = (
        "Copy legacy StudentMark SBA rows into AssessmentActivity / "
        "StudentAssessmentScore (idempotent, never deletes legacy data)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--school",
            help="Limit the backfill to a single school UUID.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report what would be created without writing anything.",
        )
        parser.add_argument(
            "--status",
            default=AssessmentActivity.Status.PUBLISHED,
            choices=AssessmentActivity.Status.values,
            help="Status for the generated activities (default: PUBLISHED).",
        )
        parser.add_argument(
            "--component",
            help=(
                "Backfill a single assessment component UUID (SBA component or "
                "main exam). Overrides the scheme-derived component set."
            ),
        )
        parser.add_argument(
            "--include-main-exam",
            action="store_true",
            help="Also backfill the schemes' main-exam components (off by default).",
        )

    def handle(self, *args, **options):
        school_id = options.get("school")
        dry_run = options["dry_run"]
        status = options["status"]
        component_id = options.get("component")

        school = None
        if school_id:
            school = School.objects.filter(pk=school_id).first()
            if school is None:
                raise CommandError(f"No school with id {school_id}.")

        # Which components to migrate. ``--component`` targets exactly one;
        # otherwise it is the union of every scheme's SBA components and, when
        # asked, its main exam.
        if component_id:
            component_ids = {component_id}
        else:
            component_ids = set(
                ReportScheme.sba_components.through.objects.values_list(
                    "assessmenttype_id", flat=True
                )
            )
            if options["include_main_exam"]:
                component_ids |= set(
                    ReportScheme.objects.values_list("main_exam_id", flat=True)
                )

        marks = StudentMark.objects.select_related(
            "assessment", "subject", "student_class", "term", "academic_year"
        )
        if school is not None:
            marks = marks.filter(school=school)
        if component_ids:
            marks = marks.filter(assessment_id__in=component_ids)
        else:
            marks = marks.none()

        groups = {}
        for mark in marks.iterator():
            key = (
                mark.school_id,
                mark.assessment_id,
                mark.subject_id,
                mark.student_class_id,
                mark.term_id,
                mark.academic_year_id,
            )
            groups.setdefault(key, []).append(mark)

        activities_created = 0
        scores_created = 0
        scores_updated = 0

        with transaction.atomic():
            for (
                school_id,
                component_id,
                subject_id,
                klass_id,
                term_id,
                academic_year_id,
            ), group in groups.items():
                component = group[0].assessment
                klass = group[0].student_class
                term = group[0].term
                academic_year = group[0].academic_year
                subject = group[0].subject

                total_marks = Decimal(component.max_score or 0)
                if total_marks <= 0:
                    # A component with no usable max score cannot back a
                    # positive-marks activity; skip rather than fail the run.
                    self.stderr.write(
                        self.style.WARNING(
                            f"Skipping {component.name}: max_score is not "
                            f"positive ({component.max_score})."
                        )
                    )
                    continue

                name = f"{component.name}"
                activity, created = AssessmentActivity.objects.get_or_create(
                    school_id=school_id,
                    component_id=component_id,
                    subject_id=subject_id,
                    klass_id=klass_id,
                    term_id=term_id,
                    name=name,
                    defaults={
                        "academic_year_id": academic_year_id,
                        "total_marks": total_marks,
                        "status": status,
                        "description": "Imported from legacy StudentMark records.",
                    },
                )
                if created:
                    activities_created += 1

                for mark in group:
                    if mark.score is None:
                        score_value = None
                        score_status = (
                            StudentAssessmentScore.ScoreStatus.NOT_APPLICABLE
                        )
                    else:
                        score_value = mark.score
                        score_status = StudentAssessmentScore.ScoreStatus.SCORED

                    _, score_created = (
                        StudentAssessmentScore.objects.update_or_create(
                            activity=activity,
                            student_id=mark.student_id,
                            defaults={
                                "school_id": school_id,
                                "score": score_value,
                                "status": score_status,
                                "remarks": mark.teacher_remarks or "",
                            },
                        )
                    )
                    if score_created:
                        scores_created += 1
                    else:
                        scores_updated += 1

            if dry_run:
                transaction.set_rollback(True)

        prefix = "[dry-run] " if dry_run else ""
        self.stdout.write(
            self.style.SUCCESS(
                f"{prefix}Legacy groups: {len(groups)} | activities created: "
                f"{activities_created} | scores created: {scores_created} | "
                f"scores updated: {scores_updated}"
            )
        )
        if not dry_run and activities_created:
            self.stdout.write(
                "Backfilled activities now feed the SBA for their components. "
                "Legacy StudentMark rows are left untouched and are used only "
                "for components that have no activities."
            )
