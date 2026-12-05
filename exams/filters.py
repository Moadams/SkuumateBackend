import django_filters

from exams.models import AssessmentActivity, AssessmentType, StudentAssessmentScore, StudentReport


class AssessmentTypeFilter(django_filters.FilterSet):
    is_active = django_filters.BooleanFilter()

    class Meta:
        model = AssessmentType
        fields = ('is_active',)

class StudentReportFilter(django_filters.FilterSet):
    status = django_filters.CharFilter()

    class Meta:
        model = StudentReport 
        fields = ('status',)


class AssessmentActivityFilter(django_filters.FilterSet):
    academic_year = django_filters.UUIDFilter(field_name="academic_year_id")
    term = django_filters.UUIDFilter(field_name="term_id")
    klass = django_filters.UUIDFilter(field_name="klass_id")
    subject = django_filters.UUIDFilter(field_name="subject_id")
    component = django_filters.UUIDFilter(field_name="component_id")
    status = django_filters.CharFilter()
    assessment_date = django_filters.DateFromToRangeFilter()

    class Meta:
        model = AssessmentActivity
        fields = (
            "academic_year",
            "term",
            "klass",
            "subject",
            "component",
            "status",
            "assessment_date",
        )


class StudentAssessmentScoreFilter(django_filters.FilterSet):
    activity = django_filters.UUIDFilter(field_name="activity_id")
    student = django_filters.UUIDFilter(field_name="student_id")
    subject = django_filters.UUIDFilter(field_name="activity__subject_id")
    term = django_filters.UUIDFilter(field_name="activity__term_id")
    component = django_filters.UUIDFilter(field_name="activity__component_id")
    status = django_filters.CharFilter()

    class Meta:
        model = StudentAssessmentScore
        fields = ("activity", "student", "subject", "term", "component", "status")
