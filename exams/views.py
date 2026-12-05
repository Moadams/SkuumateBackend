from django.db import transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import generics, serializers, status
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.filters import OrderingFilter, SearchFilter
from rest_framework.views import APIView

from academics.models import (
    AcademicYear,
    Class,
    ClassTeacher,
    GradingSystem,
    Subject,
    SubjectTeacher,
    Term,
)
from communications.services.report_distribution import ReportDistributionService
from core.mixins import AuditLogMixin, ExportMixin
from core.models import AuditLog
from core.permissions import IsAdmin, IsAdminOrReadOnly, IsAdminOrTeacher, IsTeacher
from core.responses import ApiResponse
from core.school_permissions import school_permission
from core.teacher_scope import TeacherScopedQuerysetMixin, needs_teacher_scope
from core.utils import log_action
from exams.filters import (
    AssessmentActivityFilter,
    AssessmentTypeFilter,
    StudentAssessmentScoreFilter,
    StudentReportFilter,
)
from exams.models import (
    AssessmentActivity,
    AssessmentType,
    ReportScheme,
    StudentAssessmentScore,
    StudentMark,
    StudentReport,
    StudentReportSubjectScore,
)
from exams.serializers import (
    AssessmentActivitySerializer,
    AssessmentActivityWriteSerializer,
    AssessmentTypeSerializer,
    BulkActivityScoresSerializer,
    GenerateReportResponseSerializer,
    HeadTeacherRemarksSerializer,
    PublishReportsSerializer,
    ReportSchemeSerializer,
    ReportTeacherRemarksSerializer,
    ScoreUpdateSerializer,
    SendStudentReportSerializer,
    StudentAssessmentScoreSerializer,
    StudentMarkCreationSerializer,
    StudentMarkSerializer,
    StudentReportDetailSerializer,
    StudentReportGeneratorSerializer,
    StudentReportSerializer,
    SubjectScoreSerializer,
)
from exams.services.assessment_aggregation import AssessmentAggregationService
from exams.services.assessment_service import AssessmentService
from exams.services.report_generation_service import ReportGenerationService
from students.models import Enrollment, Student


# from exams.services import generate_class_report
class AssessmentTypeListCreateView(TeacherScopedQuerysetMixin, AuditLogMixin, ExportMixin, generics.ListCreateAPIView):
    permission_classes = [school_permission(read="exams.view", write="exams.manage")]
    serializer_class = AssessmentTypeSerializer
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_class = AssessmentTypeFilter
    search_fields = ["name"]
    ordering_fields = ["created_at"]
    ordering = ["name"]
    audit_resource = "AssessmentType"

    def get_queryset(self):
        return AssessmentType.objects.filter(school = self.request.user.school)

    def get_audit_description(self, instance):
        return f"Assessment type {instance.name} created."

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)
        if page is not None:
            serializer = self.get_serializer(page, many=True)
            return self.get_paginated_response(serializer.data)
        serializer = self.get_serializer(queryset, many=True)
        return ApiResponse.success(data = serializer.data)

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data = request.data)
        serializer.is_valid(raise_exception =  True)
        assessment_type = self.perform_create(serializer)
        return ApiResponse.created(
            message = "Assessment type created successfully",
            data = self.get_serializer(assessment_type).data
        )

class AssementTypeDetailView(TeacherScopedQuerysetMixin, AuditLogMixin, generics.RetrieveUpdateDestroyAPIView):
    permission_classes = [school_permission(read="exams.view", write="exams.manage")]
    serializer_class = AssessmentTypeSerializer
    audit_resource = "AssessmentType"

    def get_queryset(self):
        return AssessmentType.objects.filter(school = self.request.user.school)

    def retrieve(self, reqeust, *args, **kwargs):
        instance = self.get_object()
        return ApiResponse.success(data = self.get_serializer(instance).data)


class ReportSchemeListCreateView(TeacherScopedQuerysetMixin, AuditLogMixin, ExportMixin, generics.ListCreateAPIView):
    permission_classes = [school_permission(read="exams.view", write="exams.manage")]
    serializer_class = ReportSchemeSerializer
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    search_fields = ["name"]
    ordering_fields = ["created_at"]
    ordering = ["name"]
    audit_resource = "ReportScheme"

    def get_queryset(self):
        return ReportScheme.objects.filter(school = self.request.user.school)

    def get_audit_description(self, instance):
        return f'Report scheme {instance.name} created'


    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)
        if page is not None:
            serializer = self.get_serializer(page, many=True)
            return self.get_paginated_response(serializer.data)
        serializer = self.get_serializer(queryset, many=True)
        return ApiResponse.success(data = serializer.data)

class ReportSchemeDetailView(TeacherScopedQuerysetMixin, AuditLogMixin, generics.RetrieveUpdateDestroyAPIView):
    permission_classes = [school_permission(read="exams.view", write="exams.manage")]
    serializer_class = ReportSchemeSerializer
    audit_resource = "ReportScheme"

    def get_queryset(self):
        return ReportScheme.objects.filter(school = self.request.user.school)

class StudentMarksListView(TeacherScopedQuerysetMixin, generics.ListAPIView):
    permission_classes = [school_permission(read="exams.view")]
    serializer_class = StudentMarkSerializer
    pagination_class = None

    def get_queryset(self):
        school = self.request.user.school

        assessment_id = self.request.query_params.get("assessment_id")
        subject_id = self.request.query_params.get("subject_id")

        queryset = StudentMark.objects.filter(
            school=school,
            student_class_id=self.kwargs["class_id"],
            term__is_current=True,
        ).select_related("student")

        if assessment_id:
            queryset = queryset.filter(assessment_id=assessment_id)

        if subject_id:
            queryset = queryset.filter(subject_id=subject_id)

        return queryset

    def list(self, request, *args, **kwargs):
        school = request.user.school
        class_id = self.kwargs["class_id"]

        assessment_id = request.query_params.get("assessment_id")
        subject_id = request.query_params.get("subject_id")

        if not assessment_id:
            return ApiResponse.error(
                message="assessment_id is required."
            )

        if not subject_id:
            return ApiResponse.error(
                message="subject_id is required."
            )

        current_term = (
            Term.objects.select_related("academic_year")
            .filter(
                school=school,
                is_current=True,
            )
            .first()
        )

        if not current_term:
            return ApiResponse.error(
                message="No current academic term set for this school."
            )

        enrolled_students = (
            Enrollment.objects.filter(
                klass_id=class_id,
                academic_year=current_term.academic_year,
                is_active=True,
            )
            .select_related("student")
            .order_by("student__last_name", "student__first_name")
        )

        existing_marks = {
            mark.student_id: mark
            for mark in self.get_queryset()
        }

        registry_data = []

        for enrollment in enrolled_students:
            student = enrollment.student
            mark = existing_marks.get(student.id)

            registry_data.append(
                {
                    "id": student.id,
                    "name": student.full_name,
                    "student_id": student.student_id,
                    "score": mark.score if mark else "",
                    "teacher_remarks": (
                        mark.teacher_remarks if mark else ""
                    ),
                }
            )

        return ApiResponse.success(data=registry_data)

class StudentMarkBulkView(TeacherScopedQuerysetMixin, AuditLogMixin, generics.CreateAPIView):
    permission_classes = (
        school_permission(create="exams.enter_scores"),
    )
    serializer_class = StudentMarkCreationSerializer
    audit_resource = "StudentMark"

    def get_queryset(self):
        return StudentMark.objects.filter(
            school=self.request.user.school
        ).select_related('student')

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        from .serializers import BulkMarksRequestSerializer
        payload = BulkMarksRequestSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        submitted = payload.validated_data
        school = request.user.school
        current_term = Term.objects.select_related("academic_year").filter(school=school, is_current=True).first()

        if not current_term:
            return ApiResponse.error(message="Cannot save marks: No active term found.")

        # check if teacher is assigned to that subject for the class
        teacher_subjects = SubjectTeacher.objects.filter(
            teacher=request.user.staff_profile,
            subject_id=request.data['subject'],
            klass_id=request.data['student_class'],
        )
        if not teacher_subjects.exists():
            return ApiResponse.error(message="Cannot save marks: Teacher is not assigned to this subject for this class.")

        marks_data = submitted['marks']
        results = []

        for item in marks_data:

            instance = StudentMark.objects.filter(
                school=school,
                student_id=item.get('student'),
                assessment_id=request.data['assessment'],
                subject_id=request.data['subject'],
                term=current_term
            ).first()

            # Prepare data for the serializer
            data = {
                "student": item.get('student'),
                "score": item.get('score') if item.get('score') != "" else None,
                "assessment": request.data['assessment'],
                "subject": request.data['subject'],
                "student_class": request.data['student_class'],
                "term": current_term.id,
                "academic_year": current_term.academic_year.id,
                "teacher_remarks": item.get('teacher_remarks', ""),
                "teacher": getattr(request.user, 'staff_profile', None).id if hasattr(request.user, 'staff_profile') else None
            }

            serializer = self.get_serializer(instance, data=data, partial=True, context = {"request":request}) if instance else self.get_serializer(data=data, context = {"request":request})

            serializer.is_valid(raise_exception=True)
            self.perform_create(serializer)
            results.append(serializer.data)

        return ApiResponse.success(message="Marks updated successfully", data=results)

class ClassReportGenerationValidityView(APIView):
    permission_classes = [school_permission(read="reports.view")]
    def get(self, request, class_id):
        school = request.user.school
        current_term = Term.objects.filter(school=school, is_current=True).first()

        try:
            school_class = Class.objects.get(id=class_id, school=school)
        except Class.DoesNotExist:
            return ApiResponse.error(message="Class not found.", status=404)

        # check if the class is assigned a report scheme for the current term
        scheme = school_class.report_schemes.filter(term = current_term).first()

        grading_scheme = GradingSystem.objects.filter(school=school, is_default=True).first()


        context = {
            "scheme": scheme.id,
            "grading_scheme_name": grading_scheme.name if grading_scheme else None,
            "sba_scaling": scheme.sba_scaling if scheme else None,
            "exam_scaling": scheme.exam_scaling if scheme else None,
            "subjects_count": school_class.class_subjects.count(),
            "grading_scheme": grading_scheme.id if grading_scheme else None,
            "term": current_term.get_name_display(),
            "academic_year": current_term.academic_year.name
        }

        if not current_term:
            return ApiResponse.error(message="No active term found for this school.", status_code=status.HTTP_400_BAD_REQUEST)
        return ApiResponse.success(data=context)

class GenerateClassReportView(APIView):
    permission_classes = [school_permission(create="reports.approve")]
    def post(self, request):
        serializer = StudentReportGeneratorSerializer(data = request.data)
        serializer.is_valid(raise_exception = True)
        data = serializer.validated_data

        school = request.user.school

        klass = get_object_or_404(
            Class, id=data["class_id"], school=school, is_active=True
        )

        report_scheme = get_object_or_404(
            ReportScheme.objects.prefetch_related("sba_components"),
            id=data["report_scheme_id"],
            school=school,
        )

        grading_system = get_object_or_404(
            GradingSystem,
            id=data["grading_system_id"],
            school=school,
        )

        term = (
            Term.objects.select_related("academic_year")
            .filter(school=school, is_current=True)
            .first()
        )

        if not term:
            return ApiResponse.error(
                message = "There is no current active term."
            )

        result = ReportGenerationService.generate(
            school=school,
            klass=klass,
            report_scheme=report_scheme,
            grading_system=grading_system,
            term=term,
        )
        return ApiResponse.success(message = "Reports generated", data=result)

class StudentReportListView(TeacherScopedQuerysetMixin, generics.ListAPIView):
    permission_classes = (school_permission(read="reports.view"),)
    serializer_class = StudentReportSerializer
    filterset_class = StudentReportFilter
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    search_fields = ["student__first_name", "student__last_name", "student__student_id"]
    ordering_fields = ["created_at"]
    ordering = ["-created_at"]

    def get_queryset(self):
        return StudentReport.objects.filter(
            school=self.request.user.school,
            term = self.kwargs['term_id'],
            student_class_id = self.kwargs['class_id']
        ).select_related('student', 'term', 'academic_year')

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)
        if page is not None:
            serializer = self.get_serializer(page, many=True)
            return self.get_paginated_response(serializer.data)
        serializer = self.get_serializer(queryset, many=True)
        return ApiResponse.success(data = serializer.data)

class StudentReportDetailView(TeacherScopedQuerysetMixin, AuditLogMixin, generics.RetrieveUpdateAPIView):
    permission_classes = (
        school_permission(read="reports.view", write="reports.view"),
    )
    serializer_class = StudentReportDetailSerializer

    def get_queryset(self):
        return StudentReport.objects.filter(
            school=self.request.user.school
        ).select_related('student', 'term', 'academic_year', 'school'
        ).prefetch_related('subject_scores__student_report')


class SendStudentReportView(APIView):
    permission_classes = (school_permission(create="reports.send"),)

    def post(self, request, pk):
        serializer = SendStudentReportSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        report = get_object_or_404(
            StudentReport.objects.filter(
                school=request.user.school,
                student__school=request.user.school,
            )
            .select_related(
                "school",
                "student",
                "student_class",
                "term",
                "academic_year",
            )
            .prefetch_related("subject_scores__subject"),
            pk=pk,
        )
        if report.status != StudentReport.ReportStatus.PUBLISHED:
            return ApiResponse.error(
                message="Only published student reports can be sent.",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        if needs_teacher_scope(request.user):
            profile = getattr(request.user, "staff_profile", None)
            if profile is None:
                raise PermissionDenied(
                    "You are not assigned to this report's class."
                )
            class_assignment = ClassTeacher.objects.filter(
                school_id=request.user.school_id,
                klass_id=report.student_class_id,
                teacher=profile,
                is_active=True,
            ).filter(
                Q(academic_year=report.academic_year)
                | Q(academic_year__isnull=True)
            ).exists()
            subject_assignment = SubjectTeacher.objects.filter(
                school_id=request.user.school_id,
                klass_id=report.student_class_id,
                teacher=profile,
                is_active=True,
            ).exists()
            if not (class_assignment or subject_assignment):
                raise PermissionDenied(
                    "You are not assigned to this report's class."
                )

        try:
            result = ReportDistributionService.send_direct(
                report,
                channel=serializer.validated_data["channel"],
                user=request.user,
            )
        except ValueError as exc:
            return ApiResponse.error(message=str(exc))

        log_action(
            action=AuditLog.Action.UPDATE,
            resource="StudentReport",
            resource_id=str(report.pk),
            description="Sent student report directly to linked guardians",
            metadata={
                "channel": result["channel"],
                "sent": result["sent"],
                "failed": result["failed"],
                "sms_credits_used": result["sms_credits_used"],
            },
            request=request,
        )

        if result["sent"] == 0:
            return ApiResponse.error(
                message="The report could not be delivered to any guardian.",
                errors=result,
                status_code=status.HTTP_502_BAD_GATEWAY,
            )
        message = (
            "Report sent to all reachable guardians."
            if not result["failed"]
            else "Report sent, but some guardian deliveries failed."
        )
        return ApiResponse.success(data=result, message=message)


class StudentReportSubjectScoreListView(TeacherScopedQuerysetMixin, generics.ListAPIView):
    permission_classes = (
        school_permission(read="reports.view"),
    )
    serializer_class = SubjectScoreSerializer
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    search_fields = ["student__first_name", "student__last_name"]
    ordering_fields = ["student__first_name"]
    ordering = ["-student__first_name"]

    def get_queryset(self):
        return StudentReportSubjectScore.objects.filter(
            student_report__school=self.request.user.school,
            subject_id = self.kwargs['subject_id'],
            student_report__term_id = self.kwargs['term_id'],
            student_report__student_class_id = self.kwargs['class_id']
        ).select_related("student")

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)
        if page is not None:
            serializer = self.get_serializer(page, many=True)
            return self.get_paginated_response(serializer.data)
        serializer = self.get_serializer(queryset, many=True)
        return ApiResponse.success(data = serializer.data)


class StudentReportTeacherRemarksView(TeacherScopedQuerysetMixin, AuditLogMixin, generics.UpdateAPIView):
    permission_classes = [school_permission(write="exams.enter_scores")]
    serializer_class = ReportTeacherRemarksSerializer
    audit_resource = "StudentReport"

    def get_queryset(self):
        return StudentReport.objects.filter(school = self.request.user.school)

    def get_audit_description(self, instance):
        return "Student report's teacher remarks has been updated"

    def update(self, request, *args, **kwargs):
        instance = self.get_object()

        data = request.data.copy()
        data["teacher"] = request.user.full_name

        serializer = self.get_serializer(data = data, instance = instance, partial=True)
        serializer.is_valid(raise_exception = True)
        self.perform_update(serializer)
        return ApiResponse.success("Teacher remarks updated")


class StudentReportHeadteacherRemarksView(TeacherScopedQuerysetMixin, AuditLogMixin, generics.UpdateAPIView):
    permission_classes = [school_permission(write="reports.approve")]
    serializer_class = HeadTeacherRemarksSerializer
    audit_resource = "StudentReport"

    def get_queryset(self):
        return StudentReport.objects.filter(school = self.request.user.school)

    def get_audit_description(self, instance):
        return "Student report's headteacher remarks has been updated"

    def update(self, request, *args, **kwargs):
        instance = self.get_object()

        data = request.data.copy()
        data["headteacher"] = request.user.full_name

        serializer = self.get_serializer(data = data, instance = instance, partial=True)
        serializer.is_valid(raise_exception = True)
        self.perform_update(serializer)
        return ApiResponse.success("Head Teacher remarks updated")

class PublishStudentReportsView(APIView):
    permission_classes = (school_permission(write="reports.approve"),)

    @transaction.atomic
    def post(self, request):
        serializer = PublishReportsSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        from core.teacher_scope import assigned_class_ids, needs_teacher_scope

        allowed_class_ids = (
            assigned_class_ids(request.user)
            if needs_teacher_scope(request.user)
            else None
        )

        try:
            result = ReportGenerationService.publish_reports(
                school=request.user.school,
                report_ids=serializer.validated_data["reports"],
                allowed_class_ids=allowed_class_ids,
            )
        except ValueError as exc:
            return ApiResponse.error(message=str(exc))

        log_action(
            action=AuditLog.Action.UPDATE,
            resource="StudentReport",
            description=(
                f"Published {result['published']} report(s) and queued "
                f"{result['queued']} guardian delivery row(s)"
            ),
            request=request,
        )
        return ApiResponse.success(message="Reports published", data=result)


# ─── Assessment activities & scores ──────────────────────────────────────
def _scoped_activities(queryset, user):
    """Restrict an activity queryset to a teacher's assigned classes."""
    class_ids = AssessmentService.assigned_class_ids(user)
    if class_ids is None:
        return queryset
    return queryset.filter(klass_id__in=class_ids)


def _scoped_scores(queryset, user):
    """Restrict a score queryset to a teacher's assigned classes."""
    class_ids = AssessmentService.assigned_class_ids(user)
    if class_ids is None:
        return queryset
    return queryset.filter(activity__klass_id__in=class_ids)


class AssessmentActivityListCreateView(generics.ListCreateAPIView):
    permission_classes = (
        school_permission(read="exams.view", create="exams.enter_scores"),
    )
    serializer_class = AssessmentActivitySerializer
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_class = AssessmentActivityFilter
    search_fields = ["name", "description"]
    ordering_fields = ["created_at", "assessment_date", "name"]
    ordering = ["-assessment_date", "-created_at"]

    def get_queryset(self):
        queryset = (
            AssessmentActivity.objects.filter(school=self.request.user.school)
            .select_related(
                "component", "subject", "klass", "academic_year", "term", "created_by"
            )
            .annotate(scores_count=Count("student_scores"))
        )
        return _scoped_activities(queryset, self.request.user)

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)
        if page is not None:
            serializer = self.get_serializer(page, many=True)
            return self.get_paginated_response(serializer.data)
        serializer = self.get_serializer(queryset, many=True)
        return ApiResponse.success(data=serializer.data)

    @transaction.atomic
    def create(self, request, *args, **kwargs):
        print('creating')
        serializer = AssessmentActivityWriteSerializer(
            data=request.data, context={"request": request}
        )
        serializer.is_valid(raise_exception=True)

        activity = AssessmentService.create_activity(
            school=request.user.school,
            actor=request.user,
            **serializer.validated_data,
        )
        log_action(
            action=AuditLog.Action.CREATE,
            resource="AssessmentActivity",
            resource_id=str(activity.pk),
            description=f"Assessment activity {activity.name} created.",
            request=request,
        )
        return ApiResponse.created(
            message="Assessment activity created successfully",
            data=AssessmentActivitySerializer(activity).data,
        )


class AssessmentActivityDetailView(generics.RetrieveUpdateDestroyAPIView):
    permission_classes = (
        school_permission(
            read="exams.view",
            edit="exams.enter_scores",
            delete="exams.enter_scores",
        ),
    )
    serializer_class = AssessmentActivitySerializer

    def get_queryset(self):
        queryset = AssessmentActivity.objects.filter(
            school=self.request.user.school
        ).select_related(
            "component", "subject", "klass", "academic_year", "term", "created_by"
        )
        return _scoped_activities(queryset, self.request.user)

    def retrieve(self, request, *args, **kwargs):
        instance = self.get_object()
        return ApiResponse.success(
            data=AssessmentActivitySerializer(instance).data
        )

    @transaction.atomic
    def update(self, request, *args, **kwargs):
        instance = self.get_object()
        partial = kwargs.pop("partial", False)
        serializer = AssessmentActivityWriteSerializer(
            instance, data=request.data, partial=partial, context={"request": request}
        )
        serializer.is_valid(raise_exception=True)

        activity = AssessmentService.update_activity(
            activity=instance,
            actor=request.user,
            **serializer.validated_data,
        )
        log_action(
            action=AuditLog.Action.UPDATE,
            resource="AssessmentActivity",
            resource_id=str(activity.pk),
            description=f"Assessment activity {activity.name} updated.",
            request=request,
        )
        return ApiResponse.success(
            message="Assessment activity updated successfully",
            data=AssessmentActivitySerializer(activity).data,
        )

    @transaction.atomic
    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        resource_id = str(instance.pk)
        name = instance.name
        AssessmentService.delete_activity(activity=instance, actor=request.user)
        log_action(
            action=AuditLog.Action.DELETE,
            resource="AssessmentActivity",
            resource_id=resource_id,
            description=f"Assessment activity {name} deleted.",
            request=request,
        )
        return ApiResponse.success(message="Assessment activity deleted.")


class _ActivityStatusView(APIView):
    """Base class for publish / complete / lock / unlock transitions."""

    target_status = None

    def get_queryset(self):
        queryset = AssessmentActivity.objects.filter(
            school=self.request.user.school
        )
        return _scoped_activities(queryset, self.request.user)

    @transaction.atomic
    def post(self, request, pk):
        activity = get_object_or_404(self.get_queryset(), pk=pk)
        activity = AssessmentService.set_status(
            activity=activity, actor=request.user, status=self.target_status
        )
        log_action(
            action=AuditLog.Action.UPDATE,
            resource="AssessmentActivity",
            resource_id=str(activity.pk),
            description=(
                f"Assessment activity {activity.name} set to {activity.status}."
            ),
            request=request,
        )
        return ApiResponse.success(
            message=f"Assessment marked {activity.get_status_display().lower()}.",
            data=AssessmentActivitySerializer(activity).data,
        )


class AssessmentActivityPublishView(_ActivityStatusView):
    permission_classes = (school_permission(create="exams.approve_scores"),)
    target_status = AssessmentActivity.Status.PUBLISHED


class AssessmentActivityCompleteView(_ActivityStatusView):
    permission_classes = (school_permission(create="exams.approve_scores"),)
    target_status = AssessmentActivity.Status.COMPLETED


class AssessmentActivityLockView(_ActivityStatusView):
    permission_classes = (school_permission(create="exams.lock_assessments"),)
    target_status = AssessmentActivity.Status.LOCKED


class AssessmentActivityUnlockView(_ActivityStatusView):
    permission_classes = (school_permission(create="exams.lock_assessments"),)
    target_status = AssessmentActivity.Status.DRAFT


class AssessmentActivityRosterView(generics.GenericAPIView):
    """Every enrolled student for an activity, with their current score."""

    permission_classes = (school_permission(read="exams.view"),)
    serializer_class = AssessmentActivitySerializer

    def get_queryset(self):
        queryset = AssessmentActivity.objects.filter(
            school=self.request.user.school
        ).select_related("component", "subject", "klass", "academic_year", "term")
        return _scoped_activities(queryset, self.request.user)

    def get(self, request, pk):
        activity = get_object_or_404(self.get_queryset(), pk=pk)
        return ApiResponse.success(
            data={
                "activity": AssessmentActivitySerializer(activity).data,
                "students": AssessmentService.activity_roster(activity=activity),
            }
        )


class AssessmentActivityBulkScoreView(generics.GenericAPIView):
    permission_classes = (school_permission(create="exams.enter_scores"),)
    serializer_class = BulkActivityScoresSerializer

    def get_queryset(self):
        queryset = AssessmentActivity.objects.filter(
            school=self.request.user.school
        )
        return _scoped_activities(queryset, self.request.user)

    @transaction.atomic
    def post(self, request, pk):
        activity = get_object_or_404(self.get_queryset(), pk=pk)
        serializer = BulkActivityScoresSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        result = AssessmentService.bulk_upsert_scores(
            activity=activity,
            actor=request.user,
            items=serializer.validated_data["scores"],
        )
        log_action(
            action=AuditLog.Action.UPDATE,
            resource="StudentAssessmentScore",
            resource_id=str(activity.pk),
            description=(
                f"Recorded scores for {activity.name}: "
                f"{result['created']} created, {result['updated']} updated."
            ),
            request=request,
        )
        return ApiResponse.success(
            message="Scores saved successfully.",
            data={
                **result,
                "students": AssessmentService.activity_roster(activity=activity),
            },
        )


class StudentAssessmentScoreUpdateView(generics.GenericAPIView):
    permission_classes = (school_permission(edit="exams.enter_scores"),)
    serializer_class = ScoreUpdateSerializer

    def get_queryset(self):
        queryset = StudentAssessmentScore.objects.filter(
            school=self.request.user.school
        ).select_related("activity")
        return _scoped_scores(queryset, self.request.user)

    @transaction.atomic
    def patch(self, request, pk):
        score = get_object_or_404(self.get_queryset(), pk=pk)
        serializer = ScoreUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        score = AssessmentService.update_score(
            score=score,
            actor=request.user,
            score_value=data.get("score"),
            status=data.get("status"),
            remarks=data.get("remarks"),
        )
        log_action(
            action=AuditLog.Action.UPDATE,
            resource="StudentAssessmentScore",
            resource_id=str(score.pk),
            description=f"Score for {score.activity.name} updated.",
            request=request,
        )
        return ApiResponse.success(
            message="Score updated successfully.",
            data=StudentAssessmentScoreSerializer(score).data,
        )


class StudentAssessmentHistoryView(generics.ListAPIView):
    """All assessment-activity scores recorded for one student."""

    permission_classes = (school_permission(read="exams.view"),)
    serializer_class = StudentAssessmentScoreSerializer
    filter_backends = [DjangoFilterBackend, OrderingFilter]
    filterset_class = StudentAssessmentScoreFilter
    ordering_fields = ["created_at", "activity__assessment_date"]
    ordering = ["-activity__assessment_date", "-created_at"]

    def get_queryset(self):
        queryset = (
            StudentAssessmentScore.objects.filter(
                school=self.request.user.school,
                student_id=self.kwargs["student_id"],
            )
            .select_related(
                "student",
                "activity",
                "activity__component",
                "activity__subject",
                "activity__term",
            )
        )
        return _scoped_scores(queryset, self.request.user)

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)
        if page is not None:
            serializer = self.get_serializer(page, many=True)
            return self.get_paginated_response(serializer.data)
        serializer = self.get_serializer(queryset, many=True)
        return ApiResponse.success(data=serializer.data)


class StudentAssessmentSummaryView(APIView):
    """Aggregated component scores, exam mark and final score for a subject."""

    permission_classes = (school_permission(read="exams.view"),)

    def get(self, request, student_id):
        school = request.user.school
        subject_id = request.query_params.get("subject_id")
        term_id = request.query_params.get("term_id")
        if not subject_id or not term_id:
            return ApiResponse.error(
                message="subject_id and term_id are required."
            )

        student = get_object_or_404(
            Student.objects.filter(school=school), pk=student_id
        )
        subject = get_object_or_404(
            Subject.objects.filter(school=school), pk=subject_id
        )
        term = get_object_or_404(
            Term.objects.filter(school=school).select_related("academic_year"),
            pk=term_id,
        )

        scheme_id = request.query_params.get("report_scheme_id")
        schemes = ReportScheme.objects.filter(school=school).prefetch_related(
            "sba_components"
        )
        if scheme_id:
            report_scheme = get_object_or_404(schemes, pk=scheme_id)
        else:
            report_scheme = schemes.first()
        if report_scheme is None:
            return ApiResponse.error(
                message="No report scheme is configured for this school."
            )

        enrollment = (
            Enrollment.objects.filter(
                school=school,
                student=student,
                academic_year=term.academic_year,
                is_active=True,
            )
            .select_related("klass")
            .first()
        )
        if enrollment is not None:
            AssessmentService.ensure_teacher_access(
                request.user, enrollment.klass, subject
            )

        summary = AssessmentAggregationService.build_student_summary(
            school=school,
            klass=enrollment.klass if enrollment is not None else None,
            student=student,
            subject=subject,
            term=term,
            report_scheme=report_scheme,
        )
        return ApiResponse.success(data=summary)


class AssessmentComponentSummaryView(APIView):
    """Aggregation summary for one component across a class and subject."""

    permission_classes = (school_permission(read="exams.view"),)

    def get(self, request, pk):
        school = request.user.school
        component = get_object_or_404(
            AssessmentType.objects.filter(school=school), pk=pk
        )

        class_id = request.query_params.get("class_id")
        subject_id = request.query_params.get("subject_id")
        term_id = request.query_params.get("term_id")
        if not class_id or not subject_id or not term_id:
            return ApiResponse.error(
                message="class_id, subject_id and term_id are required."
            )

        klass = get_object_or_404(Class.objects.filter(school=school), pk=class_id)
        subject = get_object_or_404(
            Subject.objects.filter(school=school), pk=subject_id
        )
        term = get_object_or_404(
            Term.objects.filter(school=school).select_related("academic_year"),
            pk=term_id,
        )
        AssessmentService.ensure_teacher_access(request.user, klass, subject)

        student_ids = list(
            Enrollment.objects.filter(
                school=school,
                klass=klass,
                academic_year=term.academic_year,
                is_active=True,
            ).values_list("student_id", flat=True)
        )
        aggregates = AssessmentAggregationService.component_scores(
            school=school,
            klass=klass,
            term=term,
            component=component,
            subject=subject,
            student_ids=student_ids,
        )

        results = []
        for student_id in student_ids:
            component_score = aggregates.get(student_id)
            results.append(
                {
                    "student": str(student_id),
                    "component": (
                        component_score.as_dict()
                        if component_score
                        else None
                    ),
                }
            )

        return ApiResponse.success(
            data={
                "component": {
                    "id": str(component.id),
                    "name": component.name,
                    "max_score": str(component.max_score),
                },
                "subject": {"id": str(subject.id), "name": subject.name},
                "class": {"id": str(klass.id), "name": klass.name},
                "term": {
                    "id": str(term.id),
                    "name": term.get_name_display(),
                },
                "students": results,
            }
        )


class AssessmentTypeToggleActiveView(APIView):
    permission_classes = (school_permission(write="exams.manage"),)

    @transaction.atomic
    def post(self, request, pk):
        component = get_object_or_404(
            AssessmentType.objects.filter(school=request.user.school), pk=pk
        )
        component.is_active = not component.is_active
        component.save(update_fields=["is_active", "updated_at"])
        log_action(
            action=AuditLog.Action.UPDATE,
            resource="AssessmentType",
            resource_id=str(component.pk),
            description=(
                f"Assessment component {component.name} "
                f"{'activated' if component.is_active else 'deactivated'}."
            ),
            request=request,
        )
        return ApiResponse.success(
            message=(
                f"Assessment component "
                f"{'activated' if component.is_active else 'deactivated'}."
            ),
            data=AssessmentTypeSerializer(component).data,
        )
