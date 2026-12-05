from datetime import date

from django.test import TestCase

from accounts.models import User
from guardian.enums import GuardianGender, GuardianStudentRelationship
from guardian.models import Guardian, GuardianStudent
from schools.models import School
from students.models import Student
from students.services.id_cards import build_student_card_pdf


class IdCardGuardianTests(TestCase):
    """ID cards must read guardians from guardian.GuardianStudent (guardian_links).

    ``student.guardians`` was removed with the legacy students.Guardian model and
    rendering used to crash with AttributeError when the card back was drawn.
    """

    def setUp(self):
        self.school = School.objects.create(
            name="Card School", school_code="CRD", email="card@example.com"
        )
        self.student = Student.objects.create(
            school=self.school,
            first_name="Ada",
            last_name="Lovelace",
            gender=Student.Gender.FEMALE,
            admission_date=date(2026, 1, 10),
        )

    def _link_guardian(self):
        account = User.objects.create_user(
            email="guardian@example.com",
            password="password123",
            first_name="Grace",
            last_name="Hopper",
            role=User.Role.GUARDIAN,
            school=self.school,
        )
        guardian = Guardian.objects.create(
            school=self.school,
            user_account=account,
            first_name="Grace",
            last_name="Hopper",
            phone="08012345678",
            gender=GuardianGender.FEMALE,
        )
        return GuardianStudent.objects.create(
            school=self.school,
            guardian=guardian,
            student=self.student,
            relationship=GuardianStudentRelationship.MOTHER,
        )

    def test_card_renders_with_a_linked_guardian(self):
        self._link_guardian()

        buffer = build_student_card_pdf(self.student, self.school)

        self.assertTrue(buffer.getvalue().startswith(b"%PDF"))

    def test_card_renders_without_a_guardian(self):
        buffer = build_student_card_pdf(self.student, self.school)

        self.assertTrue(buffer.getvalue().startswith(b"%PDF"))
