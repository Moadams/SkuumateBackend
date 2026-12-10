from django.test import TestCase
from rest_framework.test import APITestCase

from types import SimpleNamespace

from accounts.models import User
from communications.models import InAppNotification, Notification
from communications.services.broadcast import BroadcastService
from communications.services.in_app import InAppNotificationService
from guardian.enums import GuardianGender, GuardianStudentRelationship
from guardian.models import Guardian, GuardianStudent
from schools.models import School
from students.models import Student


class InAppNotificationServiceTests(TestCase):
    def setUp(self):
        self.school = School.objects.create(
            name="Alpha School", school_code="ALPHA", email="alpha@example.com"
        )
        self.other_school = School.objects.create(
            name="Beta School", school_code="BETA", email="beta@example.com"
        )
        self.user = User.objects.create_user(
            email="user1@example.com",
            password="pass12345",
            first_name="One",
            last_name="User",
            role=User.Role.TEACHER,
            school=self.school,
        )
        self.other = User.objects.create_user(
            email="user2@example.com",
            password="pass12345",
            first_name="Two",
            last_name="User",
            role=User.Role.TEACHER,
            school=self.school,
        )

    def test_notify_user_creates_inbox_row(self):
        n = InAppNotificationService.notify_user(
            recipient=self.user,
            title="Hello",
            body="World",
            category=InAppNotification.Category.ANNOUNCEMENT,
            action_url="/announcements/1",
            action_label="Open",
            metadata={"source": "test"},
        )
        self.assertEqual(n.recipient_id, self.user.id)
        self.assertEqual(n.school_id, self.school.id)
        self.assertFalse(n.is_read)
        self.assertIsNone(n.read_at)
        self.assertEqual(n.category, InAppNotification.Category.ANNOUNCEMENT)

    def test_notify_users_dedupes_recipients(self):
        created = InAppNotificationService.notify_users(
            recipients=[self.user, self.user, self.other],
            title="Hi",
            body="B",
        )
        self.assertEqual(len(created), 2)
        self.assertEqual(InAppNotification.objects.count(), 2)

    def test_mark_read_is_idempotent(self):
        n = InAppNotificationService.notify_user(recipient=self.user, title="Hi")
        first = InAppNotificationService.mark_read(notification=n, user=self.user)
        self.assertTrue(first.is_read)
        self.assertIsNotNone(first.read_at)
        read_at = first.read_at
        second = InAppNotificationService.mark_read(notification=first, user=self.user)
        self.assertEqual(second.read_at, read_at)

    def test_mark_read_rejects_other_user(self):
        n = InAppNotificationService.notify_user(recipient=self.user, title="Hi")
        with self.assertRaises(PermissionError):
            InAppNotificationService.mark_read(notification=n, user=self.other)

    def test_mark_all_read_only_affects_user(self):
        InAppNotificationService.notify_user(recipient=self.user, title="A")
        InAppNotificationService.notify_user(recipient=self.user, title="B")
        InAppNotificationService.notify_user(recipient=self.other, title="C")
        updated = InAppNotificationService.mark_all_read(user=self.user)
        self.assertEqual(updated, 2)
        self.assertEqual(
            InAppNotification.objects.filter(recipient=self.user, is_read=False).count(), 0
        )
        self.assertEqual(
            InAppNotification.objects.filter(recipient=self.other, is_read=False).count(), 1
        )


class InAppNotificationApiTests(APITestCase):
    def setUp(self):
        self.school = School.objects.create(
            name="Alpha School", school_code="ALPHA2", email="alpha2@example.com"
        )
        self.user = User.objects.create_user(
            email="inbox1@example.com",
            password="pass12345",
            first_name="Inbox",
            last_name="Owner",
            role=User.Role.TEACHER,
            school=self.school,
        )
        self.other = User.objects.create_user(
            email="inbox2@example.com",
            password="pass12345",
            first_name="Other",
            last_name="User",
            role=User.Role.TEACHER,
            school=self.school,
        )

    def _auth(self, user):
        self.client.force_authenticate(user=user)

    def test_list_requires_auth(self):
        resp = self.client.get("/api/v1/communications/inbox/")
        self.assertEqual(resp.status_code, 401)

    def test_list_returns_only_own_notifications(self):
        mine = InAppNotificationService.notify_user(recipient=self.user, title="Mine")
        InAppNotificationService.notify_user(recipient=self.other, title="Theirs")
        self._auth(self.user)
        resp = self.client.get("/api/v1/communications/inbox/")
        self.assertEqual(resp.status_code, 200)
        data = resp.data["data"]
        # paginated response
        results = data["results"] if isinstance(data, dict) and "results" in data else data
        ids = [item["id"] for item in results]
        self.assertEqual(ids, [str(mine.id)])

    def test_unread_count(self):
        InAppNotificationService.notify_user(recipient=self.user, title="A")
        n2 = InAppNotificationService.notify_user(recipient=self.user, title="B")
        InAppNotificationService.mark_read(notification=n2, user=self.user)
        InAppNotificationService.notify_user(recipient=self.other, title="C")
        self._auth(self.user)
        resp = self.client.get("/api/v1/communications/inbox/unread-count/")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data["data"]["unread_count"], 1)

    def test_mark_read(self):
        n = InAppNotificationService.notify_user(recipient=self.user, title="A")
        self._auth(self.user)
        resp = self.client.post(f"/api/v1/communications/inbox/{n.id}/read/")
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.data["data"]["is_read"])
        n.refresh_from_db()
        self.assertTrue(n.is_read)
        self.assertIsNotNone(n.read_at)

    def test_mark_read_other_users_notification_returns_404(self):
        n = InAppNotificationService.notify_user(recipient=self.other, title="A")
        self._auth(self.user)
        resp = self.client.post(f"/api/v1/communications/inbox/{n.id}/read/")
        self.assertEqual(resp.status_code, 404)
        n.refresh_from_db()
        self.assertFalse(n.is_read)

    def test_mark_all_read(self):
        InAppNotificationService.notify_user(recipient=self.user, title="A")
        InAppNotificationService.notify_user(recipient=self.user, title="B")
        InAppNotificationService.notify_user(recipient=self.other, title="C")
        self._auth(self.user)
        resp = self.client.post("/api/v1/communications/inbox/read-all/")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data["data"]["updated_count"], 2)
        self.assertEqual(
            InAppNotification.objects.filter(recipient=self.user, is_read=False).count(), 0
        )
        self.assertEqual(
            InAppNotification.objects.filter(recipient=self.other, is_read=False).count(), 1
        )

    def test_filter_by_is_read_and_category(self):
        InAppNotificationService.notify_user(
            recipient=self.user, title="A", category=InAppNotification.Category.REPORT
        )
        n2 = InAppNotificationService.notify_user(
            recipient=self.user, title="B", category=InAppNotification.Category.ANNOUNCEMENT
        )
        InAppNotificationService.mark_read(notification=n2, user=self.user)
        self._auth(self.user)

        resp = self.client.get("/api/v1/communications/inbox/?is_read=false")
        self.assertEqual(resp.status_code, 200)
        results = resp.data["data"]["results"]
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["title"], "A")

        resp = self.client.get("/api/v1/communications/inbox/?category=announcement")
        results = resp.data["data"]["results"]
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["id"], str(n2.id))

    def test_pagination(self):
        for i in range(3):
            InAppNotificationService.notify_user(recipient=self.user, title=f"N{i}")
        self._auth(self.user)
        resp = self.client.get("/api/v1/communications/inbox/?page_size=2")
        self.assertEqual(resp.status_code, 200)
        data = resp.data["data"]
        self.assertEqual(data["count"], 3)
        self.assertEqual(len(data["results"]), 2)
        self.assertEqual(data["page_size"], 2)

    def test_mark_unread_and_delete(self):
        n = InAppNotificationService.notify_user(recipient=self.user, title="A")
        InAppNotificationService.mark_read(notification=n, user=self.user)
        self._auth(self.user)
        resp = self.client.post(f"/api/v1/communications/inbox/{n.id}/unread/")
        self.assertEqual(resp.status_code, 200)
        n.refresh_from_db()
        self.assertFalse(n.is_read)
        self.assertIsNone(n.read_at)

        resp = self.client.delete(f"/api/v1/communications/inbox/{n.id}/")
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(InAppNotification.objects.filter(pk=n.id).exists())

    def test_cannot_delete_other_users_notification(self):
        n = InAppNotificationService.notify_user(recipient=self.other, title="A")
        self._auth(self.user)
        resp = self.client.delete(f"/api/v1/communications/inbox/{n.id}/")
        self.assertEqual(resp.status_code, 404)
        self.assertTrue(InAppNotification.objects.filter(pk=n.id).exists())

    def test_preferences_list_and_update(self):
        self._auth(self.user)
        resp = self.client.get('/api/v1/communications/inbox/preferences/')
        self.assertEqual(resp.status_code, 200)
        cats = {row['category'] for row in resp.data['data']}
        self.assertIn('finance', cats)
        self.assertTrue(all(row['in_app_enabled'] for row in resp.data['data']))

        resp = self.client.put('/api/v1/communications/inbox/preferences/', {
            'category': 'finance', 'in_app_enabled': False
        }, format='json')
        self.assertEqual(resp.status_code, 200)
        finance = [r for r in resp.data['data'] if r['category'] == 'finance'][0]
        self.assertFalse(finance['in_app_enabled'])

        # muted category should not create rows
        row = InAppNotificationService.notify_user(
            recipient=self.user, title='Money', category=InAppNotification.Category.FINANCE
        )
        self.assertIsNone(row)
        self.assertEqual(
            InAppNotification.objects.filter(recipient=self.user, category='finance').count(), 0
        )



class BroadcastInAppMirrorTests(TestCase):
    """Queuing a broadcast must also land in the recipients' in-app inboxes."""

    def setUp(self):
        self.school = School.objects.create(
            name="Gamma School", school_code="GAM", email="gamma@example.com"
        )
        self.sender = User.objects.create_user(
            email="sender@example.com",
            password="pass12345",
            first_name="Send",
            last_name="Er",
            role=User.Role.ADMIN,
            school=self.school,
        )
        self.guardian_user = User.objects.create_user(
            email="guardian@example.com",
            password="pass12345",
            first_name="Guard",
            last_name="Ian",
            role=User.Role.GUARDIAN,
            school=self.school,
        )
        self.student = Student.objects.create(
            school=self.school,
            first_name="Pupil",
            last_name="One",
            gender=Student.Gender.MALE,
            status=Student.Status.ACTIVE,
        )
        self.guardian = Guardian.objects.create(
            school=self.school,
            user_account=self.guardian_user,
            first_name="Guard",
            last_name="Ian",
            email="guardian@example.com",
            phone="0244000000",
            gender=GuardianGender.MALE,
        )
        GuardianStudent.objects.create(
            school=self.school,
            guardian=self.guardian,
            student=self.student,
            relationship=GuardianStudentRelationship.FATHER,
        )

    def test_broadcast_creates_in_app_rows_for_guardians(self):
        BroadcastService.enqueue(
            self.school,
            user=self.sender,
            title="Sports day",
            message_body="Wear house colours on Friday.",
            channel=Notification.Channel.EMAIL,
            recipient_type=Notification.RecipientType.ALL_STUDENTS,
        )
        row = InAppNotification.objects.get(recipient=self.guardian_user)
        self.assertEqual(row.title, "Sports day")
        self.assertEqual(row.category, InAppNotification.Category.ANNOUNCEMENT)
        self.assertEqual(row.school_id, self.school.id)
        self.assertFalse(row.is_read)


class ReportPublishedInAppTests(TestCase):
    """Publishing a report notifies the student's user accounts once."""

    def setUp(self):
        self.school = School.objects.create(
            name="Delta School", school_code="DEL", email="delta@example.com"
        )
        self.student_user = User.objects.create_user(
            email="student@example.com",
            password="pass12345",
            first_name="Stu",
            last_name="Dent",
            role=User.Role.STUDENT,
            school=self.school,
        )
        self.student = Student.objects.create(
            school=self.school,
            user_account=self.student_user,
            first_name="Stu",
            last_name="Dent",
            gender=Student.Gender.FEMALE,
            status=Student.Status.ACTIVE,
        )

    def _report(self):
        term = SimpleNamespace(get_name_display=lambda: "Term 1")
        return SimpleNamespace(
            id="11111111-1111-1111-1111-111111111111",
            student_id=self.student.id,
            term_id="22222222-2222-2222-2222-222222222222",
            school=self.school,
            student=self.student,
            term=term,
        )

    def test_report_published_notifies_student_once(self):
        InAppNotificationService.notify_report_published(reports=[self._report()])
        InAppNotificationService.notify_report_published(reports=[self._report()])
        rows = InAppNotification.objects.filter(recipient=self.student_user)
        self.assertEqual(rows.count(), 1)
        row = rows.get()
        self.assertEqual(row.category, InAppNotification.Category.REPORT)
        self.assertEqual(row.metadata["audience"], "student")
