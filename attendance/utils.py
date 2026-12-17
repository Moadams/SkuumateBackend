from django.db import transaction


@transaction.atomic
def mark_bulk_attendance(school, klass, term, date, records, recorded_by):
    """
    Creates or updates attendance records for a list of students.
    Also refreshes the AttendanceSummary for the class/date.

    Returns:
        created_count, updated_count
    """
    from .models import Attendance, AttendanceSummary

    created_count = 0
    updated_count = 0

    for record in records:
        
        obj, created = Attendance.objects.update_or_create(
            school=school,
            klass=klass,
            term=term,
            student_id=record["student_id"],
            date=date,
            defaults={
                "status": record["status"],
                "remarks": record.get("remarks", ""),
                "recorded_by": recorded_by,
            },
        )
        if created:
            created_count += 1
        else:
            updated_count += 1

    # Refresh daily summary for this class
    summary, summary_created = AttendanceSummary.objects.get_or_create(
        school=school,
        klass=klass,
        date=date,
        defaults={"term": term},
    )
    if not summary_created and summary.term_id != term.id:
        summary.term = term
    summary.recompute()

    # In-app notifications for absences (best-effort, deduped per student/date).
    try:
        from communications.models import InAppNotification
        from communications.services.in_app import InAppNotificationService
        from students.models import Student

        absent_student_ids = [
            r["student_id"] for r in records if r.get("status") == Attendance.Status.ABSENT
        ]
        if absent_student_ids:
            for student in Student.objects.filter(
                pk__in=absent_student_ids, school=school
            ).select_related("user_account"):
                InAppNotificationService.notify_student_and_guardians(
                    school=school,
                    student=student,
                    category=InAppNotification.Category.ATTENDANCE,
                    title="Marked absent",
                    body=f"{student.full_name} was marked absent on {date}.",
                    action_url="/attendance",
                    action_label="View attendance",
                    metadata={
                        "source": "attendance_absent",
                        "student_id": str(student.id),
                        "date": str(date),
                        "class_id": str(klass.id),
                    },
                    dedupe_key=f"attendance-absent:{student.id}:{date}",
                )
    except Exception:
        pass

    return created_count, updated_count