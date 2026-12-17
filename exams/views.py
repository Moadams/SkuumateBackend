from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import generics, serializers, status
from rest_framework.exceptions import PermissionDenied
from rest_framework.filters import OrderingFilter, SearchFilter
from rest_framework.views import APIView

from academics.models import Class, ClassTeacher, GradingSystem, SubjectTeacher, Term
from communications.services.report_distribution import ReportDistributionService
from core.mixins import AuditLogMixin, ExportMixin
from core.models import AuditLog
from core.permissions import IsAdmin, IsAdminOrReadOnly, IsAdminOrTeacher, IsTeacher
from core.responses import ApiResponse
from core.school_permissions import school_permission
from core.teacher_scope import TeacherScopedQuerysetMixin, needs_teacher_scope
from core.utils import log_action
from exams.filters import AssessmentTypeFilter, StudentReportFilter
from exams.models import (
    AssessmentType,
    ReportScheme,
    StudentMark,
    StudentReport,
    StudentReportSubjectScore,
)
from exams.serializers import (
    AssessmentTypeSerializer,
    GenerateReportResponseSerializer,
    HeadTeacherRemarksSerializer,
    PublishReportsSerializer,
    ReportSchemeSerializer,
    ReportTeacherRemarksSerializer,
    SendStudentReportSerializer,
    StudentMarkCreationSerializer,
    StudentMarkSerializer,
    StudentReportDetailSerializer,
    StudentReportGeneratorSerializer,
    StudentReportSerializer,
    SubjectScoreSerializer,
)
from exams.services.report_generation_service import ReportGenerationService
from students.models import Enrollment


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

class StudentMarkBulkView(TeacherScopedQuerysetMixin, generics.CreateAPIView):
    """
    Bulk create/update student marks for a class/subject/term.
    - Individual CREATE/UPDATE audit rows are suppressed; one bulk entry is logged
      at the end of the request so the audit trail reflects the full operation.
    """
    permission_classes = (
        school_permission(create="exams.enter_scores"),
    )
    serializer_class = StudentMarkCreationSerializer
    audit_resource = "StudentMarkBulk"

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
                "school": school.id,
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
            serializer.save()

            results.append(serializer.data)

        # Log one bulk audit entry instead of individual create/update rows.
        log_action(
            action=AuditLog.Action.CREATE,
            resource=self.audit_resource,
            description=(
                f"Bulk marks updated for class — "
                f"{len(marks_data)} marks processed"
            ),
            request=request,
            metadata={
                "count": len(marks_data),
                "subject": request.data.get('subject'),
                "class_id": request.data.get('student_class'),
                "term": str(current_term) if current_term else None,
                "results": results[0] if len(results) > 0 else None,
            },
        )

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
        return _audit_description(
            instance,
            "Update",
            "Student report teacher remarks",
            extra_fields={"report_id": str(instance.id), "report_name": str(instance)},
        )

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
        return _audit_description(
            instance,
            "Update",
            "Student report headteacher remarks",
            extra_fields={"report_id": str(instance.id), "report_name": str(instance)},
        )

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
