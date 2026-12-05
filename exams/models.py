from django.core.exceptions import ValidationError
from django.db import models

from core.models import TimestampedModel


class AssessmentType(TimestampedModel):
    """An assessment *component* (Homework, Classwork, Main Exam ...).

    A component declares the ``max_score`` a single piece of work of this type
    is marked out of. Individual assessments recorded by a teacher live on
    :class:`AssessmentActivity`, grouped under a component; at report time a
    student's activity marks are summed and converted to the component's
    ``max_score``, and the component scores are converted to the scheme's
    scaling.
    """

    school = models.ForeignKey('schools.School', on_delete=models.CASCADE, help_text = "School for this assessment type", related_name = "assessment_types")
    name  = models.CharField(max_length = 100, help_text = "name of assessment type")
    code = models.CharField(
        max_length=30,
        blank=True,
        help_text="Stable short code, e.g. HW, CW, PRJ.",
    )
    description = models.TextField(blank=True)
    max_score = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        help_text=(
            "The mark a single assessment of this type is out of. Report "
            "generation converts aggregated activity marks to this value. "
            "Legacy SBA marks also use this as their out-of value."
        ),
    )
    is_active = models.BooleanField(default = True)

    class Meta:
        unique_together = [
            ["school", "name"]
        ]
        ordering = ["name"]

    def clean(self):
        super().clean()
        if self.max_score is not None and self.max_score <= 0:
            raise ValidationError({"max_score": "Maximum score must be positive."})

    def __str__(self):
        return f"{self.school.name} - {self.name}"

class ReportScheme(TimestampedModel):
    school = models.ForeignKey('schools.School', on_delete = models.CASCADE)
    name = models.CharField(max_length = 100, help_text = "E.g Primary Division report scheme")
    sba_components = models.ManyToManyField(AssessmentType, related_name="sba_report_schemes",help_text = "the assessments that contribute to the SBA components")
    main_exam = models.ForeignKey(AssessmentType, on_delete=models.PROTECT, related_name="exam_report_schemes", help_text = "the assessment that serve as the main exam")
    sba_scaling = models.DecimalField(max_digits = 5, decimal_places = 2, default=50, help_text = "Weight for SBA (e.g 40 for 40%)")
    exam_scaling = models.DecimalField(max_digits = 5, decimal_places = 2, default=50, help_text = "Weight for Main exam (e.g 60 for 60%)")

    def __str__(self):
        return f"{self.name}"

    def clean(self):
        if (self.sba_scaling + self.exam_scaling) != 100:
            raise ValidationError("SBA scaling and exam scaling should must sum to 100")

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["name", "school"],
                name="unique_reportscheme_per_school"
            )
        ]

class StudentMark(TimestampedModel):
    school = models.ForeignKey('schools.School', on_delete=models.CASCADE)
    student = models.ForeignKey("students.Student", on_delete = models.CASCADE)
    academic_year = models.ForeignKey("academics.AcademicYear", on_delete = models.PROTECT)
    term = models.ForeignKey("academics.Term", on_delete = models.PROTECT)
    subject = models.ForeignKey("academics.Subject", on_delete = models.PROTECT)
    assessment = models.ForeignKey(AssessmentType, on_delete = models.CASCADE)
    student_class = models.ForeignKey("academics.Class", on_delete = models.PROTECT)
    score = models.DecimalField(max_digits = 5, decimal_places = 2, null=True, blank=True)
    teacher_remarks = models.TextField(blank = True)
    teacher = models.ForeignKey("staff.StaffProfile", on_delete = models.SET_NULL, null = True, blank = True, related_name = "given_marks")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields = ["student", "assessment", "term", "subject", "student_class"], name = "unique_student_assessment_score")
        ]
        ordering = ["student", "assessment", "term", "subject"]

    def __str__(self):
        return f"{self.student.full_name} - {self.assessment.name} ({self.term.name})"

class StudentReport(TimestampedModel):
    class ReportStatus(models.TextChoices):
        DRAFT = "DRAFT", "Draft"
        READY = "READY", "Ready"
        PUBLISHED = "PUBLISHED", "Published"
        PENDING_REMARKS = "PENDING_REMARKS", "Pending Remarks"

    school = models.ForeignKey('schools.School', on_delete=models.CASCADE)
    student = models.ForeignKey("students.Student", on_delete = models.CASCADE)
    academic_year = models.ForeignKey("academics.AcademicYear", on_delete = models.PROTECT)
    term = models.ForeignKey("academics.Term", on_delete = models.PROTECT)
    student_class = models.ForeignKey("academics.Class", on_delete = models.PROTECT)
    report_scheme = models.ForeignKey(ReportScheme, on_delete = models.PROTECT)
    overall_score = models.DecimalField(max_digits = 5, decimal_places = 2, default = 0.00)
    overall_attendance = models.PositiveSmallIntegerField(default = 0, help_text = "Number of days attended")
    overall_position = models.PositiveIntegerField(default = 0, null=True, blank=True)
    total_school_days = models.PositiveSmallIntegerField(default = 0, help_text = "Total number of school days in the term")
    teacher_remarks = models.TextField(blank = True)
    headteacher_remarks = models.TextField(blank=True)
    headteacher = models.CharField(max_length = 100,blank=True, null=True)
    teacher = models.CharField(max_length = 100, blank=True, null=True)
    promoted_to = models.CharField(max_length=50, blank=True, null=True)
    status = models.CharField(max_length = 20, choices = ReportStatus.choices, default = ReportStatus.DRAFT)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields = ["student", "term", "student_class"], name = "unique_student_report_per_term_year")
        ]
        ordering = ["student", "term", "academic_year"]

    def __str__(self):
        return f"{self.student.full_name} - {self.term.name} Report"

    def save(self, *args, **kwargs):
        if self.status != self.ReportStatus.PUBLISHED and self.teacher_remarks and self.headteacher_remarks:
            self.status = self.ReportStatus.READY
        super().save(*args, **kwargs)

class StudentReportSubjectScore(TimestampedModel):
    student_report = models.ForeignKey(StudentReport, on_delete = models.CASCADE, related_name = "subject_scores")
    student = models.ForeignKey("students.Student", on_delete = models.CASCADE,blank = True, null=True, related_name = "report_subject_scores")
    rank = models.PositiveIntegerField(null = True, blank = True)
    subject = models.ForeignKey("academics.Subject", on_delete = models.PROTECT)
    exam_score = models.DecimalField(max_digits = 5, decimal_places = 2, default = 0.00)
    sba_score = models.DecimalField(max_digits = 5, decimal_places = 2, default = 0.00)
    total_score = models.DecimalField(max_digits = 5, decimal_places = 2, default = 0.00)
    grade = models.CharField(max_length = 10, blank = True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields = ["student_report", "subject"], name = "unique_subject_score_per_report")
        ]
        ordering = ["student_report", "subject"]

    def __str__(self):
        return f"{self.student_report.student.full_name} - {self.subject.name} Score"


class AssessmentActivity(TimestampedModel):
    """A single assessment conducted by a teacher under a component.

    A component (e.g. Homework) can have many activities in the same term
    (Homework 1, Homework 2, ...). At report time their marks are summed and
    converted to the component's ``max_score`` before feeding the SBA.
    """

    class Status(models.TextChoices):
        DRAFT = "DRAFT", "Draft"
        PUBLISHED = "PUBLISHED", "Published"
        COMPLETED = "COMPLETED", "Completed"
        LOCKED = "LOCKED", "Locked"

    # Statuses in which scores/activities may no longer be freely changed.
    LOCKED_STATUSES = (Status.COMPLETED, Status.LOCKED)

    school = models.ForeignKey(
        "schools.School",
        on_delete=models.CASCADE,
        related_name="assessment_activities",
    )
    component = models.ForeignKey(
        AssessmentType,
        on_delete=models.PROTECT,
        related_name="activities",
        help_text="The assessment component this activity belongs to.",
    )
    name = models.CharField(max_length=150)
    description = models.TextField(blank=True)
    subject = models.ForeignKey(
        "academics.Subject",
        on_delete=models.PROTECT,
        related_name="assessment_activities",
    )
    klass = models.ForeignKey(
        "academics.Class",
        on_delete=models.PROTECT,
        related_name="assessment_activities",
    )
    academic_year = models.ForeignKey(
        "academics.AcademicYear",
        on_delete=models.PROTECT,
        related_name="assessment_activities",
    )
    term = models.ForeignKey(
        "academics.Term",
        on_delete=models.PROTECT,
        related_name="assessment_activities",
    )
    total_marks = models.DecimalField(max_digits=6, decimal_places=2)
    assessment_date = models.DateField(null=True, blank=True)
    due_date = models.DateField(null=True, blank=True)
    created_by = models.ForeignKey(
        "staff.StaffProfile",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_assessment_activities",
    )
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.DRAFT
    )

    class Meta:
        ordering = ["-assessment_date", "-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["school", "component", "subject", "klass", "term", "name"],
                name="unique_activity_per_component_subject_term",
            ),
            models.CheckConstraint(
                condition=models.Q(total_marks__gt=0),
                name="assessment_activity_total_marks_positive",
            ),
        ]
        indexes = [
            models.Index(
                fields=["school", "term", "klass", "subject"],
                name="act_school_term_class_subj_idx",
            ),
            models.Index(
                fields=["school", "component", "status"],
                name="act_school_component_stat_idx",
            ),
        ]

    def __str__(self):
        return f"{self.name} ({self.component.name})"

    @property
    def is_locked(self):
        return self.status in self.LOCKED_STATUSES


class StudentAssessmentScore(TimestampedModel):
    """A student's score on a single :class:`AssessmentActivity`."""

    class ScoreStatus(models.TextChoices):
        SCORED = "SCORED", "Scored"
        ABSENT = "ABSENT", "Absent"
        EXEMPTED = "EXEMPTED", "Exempted"
        NOT_APPLICABLE = "NOT_APPLICABLE", "Not applicable"

    school = models.ForeignKey(
        "schools.School",
        on_delete=models.CASCADE,
        related_name="assessment_scores",
    )
    activity = models.ForeignKey(
        AssessmentActivity,
        on_delete=models.CASCADE,
        related_name="student_scores",
    )
    student = models.ForeignKey(
        "students.Student",
        on_delete=models.CASCADE,
        related_name="assessment_scores",
    )
    score = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    status = models.CharField(
        max_length=20, choices=ScoreStatus.choices, default=ScoreStatus.SCORED
    )
    remarks = models.TextField(blank=True)
    entered_by = models.ForeignKey(
        "staff.StaffProfile",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="entered_assessment_scores",
    )
    updated_by = models.ForeignKey(
        "staff.StaffProfile",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="updated_assessment_scores",
    )

    class Meta:
        ordering = ["activity", "student"]
        constraints = [
            models.UniqueConstraint(
                fields=["activity", "student"],
                name="unique_student_score_per_activity",
            ),
            models.CheckConstraint(
                condition=models.Q(score__isnull=True) | models.Q(score__gte=0),
                name="assessment_score_non_negative",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(status="SCORED", score__isnull=False)
                    | ~models.Q(status="SCORED")
                ),
                name="assessment_score_scored_requires_value",
            ),
        ]
        indexes = [
            models.Index(
                fields=["school", "student", "activity"],
                name="score_school_student_act_idx",
            ),
        ]

    def __str__(self):
        return f"{self.student.full_name} - {self.activity.name}: {self.score}"
