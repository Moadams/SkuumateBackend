from datetime import date

from django.urls import reverse
from rest_framework.test import APITestCase

from accounts.models import User
from schools.models import School
from staff.models import StaffPosition, StaffProfile


class PlatformStaffDirectoryTests(APITestCase):
    """Superadmin-only cross-school staff directory."""

    def setUp(self):
        self.school_a = School.objects.create(
            name="Springfield Academy",
            school_code="SPA",
            email="spa@example.com",
        )
        self.school_b = School.objects.create(
            name="Riverside High",
            school_code="RVH",
            email="rvh@example.com",
        )
        self.superadmin = User.objects.create_user(
            email="root@platform.com",
            password="password123",
            first_name="Platform",
            last_name="Ops",
            role=User.Role.SUPERADMIN,
            school=None,
        )
        self.school_admin = User.objects.create_user(
            email="admin@spa.com",
            password="password123",
            first_name="School",
            last_name="Admin",
            role=User.Role.ADMIN,
            school=self.school_a,
        )
        self.position = StaffPosition.objects.create(
            school=self.school_a,
            name="Teacher",
            is_system=True,
        )
        self.ada = StaffProfile.objects.create(
            school=self.school_a,
            first_name="Ada",
            last_name="Mensah",
            email="ada@spa.example.com",
            role=User.Role.TEACHER,
            date_joined=date(2024, 1, 15),
        )
        self.ada.positions.add(self.position)
        self.kofi = StaffProfile.objects.create(
            school=self.school_a,
            first_name="Kofi",
            last_name="Owusu",
            email="kofi@spa.example.com",
            role=User.Role.TEACHER,
            date_joined=date(2025, 2, 1),
        )
        self.river = StaffProfile.objects.create(
            school=self.school_b,
            first_name="River",
            last_name="Stone",
            email="river@rvh.example.com",
            role=User.Role.FINANCE_MANAGER,
            date_joined=date(2023, 9, 1),
        )

    def _list(self, params=None, user=None):
        self.client.force_authenticate(user or self.superadmin)
        return self.client.get(reverse("platform-staff-list"), params or {})

    # ── Access control ────────────────────────────────────────────────

    def test_superadmin_sees_staff_from_every_school(self):
        response = self._list()

        self.assertEqual(response.status_code, 200)
        data = response.data["data"]
        self.assertEqual(data["count"], 3)
        self.assertEqual(
            {row["school_name"] for row in data["results"]},
            {"Springfield Academy", "Riverside High"},
        )

    def test_school_admin_cannot_use_the_platform_directory(self):
        self.assertEqual(self._list(user=self.school_admin).status_code, 403)

    def test_anonymous_is_unauthorized(self):
        self.client.force_authenticate(None)
        response = self.client.get(reverse("platform-staff-list"))
        self.assertEqual(response.status_code, 401)

    # ── Filtering any column ──────────────────────────────────────────

    def test_filter_on_a_local_column(self):
        response = self._list({"employee_id__icontains": self.ada.employee_id})

        results = response.data["data"]["results"]
        self.assertEqual([row["id"] for row in results], [str(self.ada.id)])

    def test_filter_on_a_related_school_column(self):
        response = self._list({"school__name__icontains": "riverside"})

        results = response.data["data"]["results"]
        self.assertEqual([row["first_name"] for row in results], ["River"])

    def test_filter_on_a_related_user_column(self):
        user = User.objects.create_user(
            email="linked@rvh.example.com",
            password="password123",
            first_name="Linked",
            last_name="Account",
            role=User.Role.STAFF,
            school=self.school_b,
        )
        self.river.user = user
        self.river.save(update_fields=["user"])

        response = self._list({"user__email": "linked@rvh.example.com"})

        results = response.data["data"]["results"]
        self.assertEqual([row["id"] for row in results], [str(self.river.id)])

    def test_unknown_filter_field_returns_400(self):
        response = self._list({"not_a_column": "x"})

        self.assertEqual(response.status_code, 400)
        self.assertIn("not_a_column", response.data["errors"])

    def test_credential_fields_cannot_be_filtered(self):
        response = self._list({"user__password": "pbkdf2_sha256$"})

        self.assertEqual(response.status_code, 400)
        self.assertIn("user__password", response.data["errors"])

    def test_filter_by_exact_school_id(self):
        response = self._list({
            "school_id": str(self.school_b.id),
            "paginate": "false",
        })

        ids = [row["id"] for row in response.data["data"]]
        self.assertEqual(ids, [str(self.river.id)])

        by_column = self._list({"school": str(self.school_b.id)})
        self.assertEqual(by_column.data["data"]["count"], 1)

    def test_filter_by_school_id_with_a_lookup(self):
        response = self._list({
            "school_id__in": f"{self.school_a.id},{self.school_b.id}",
            "paginate": "false",
        })

        self.assertEqual(len(response.data["data"]), 3)

    # ── Pagination (default and opt-out) ──────────────────────────────

    def test_paginated_by_default(self):
        response = self._list({"page_size": 2})

        data = response.data["data"]
        self.assertEqual(data["count"], 3)
        self.assertEqual(data["total_pages"], 2)
        self.assertEqual(len(data["results"]), 2)

    def test_paginate_false_returns_the_full_list(self):
        response = self._list({"paginate": "false"})

        data = response.data["data"]
        self.assertIsInstance(data, list)
        self.assertEqual(len(data), 3)

    # ── Ordering and representation ───────────────────────────────────

    def test_ordering_on_a_related_column(self):
        response = self._list({"ordering": "-school__name", "paginate": "false"})

        schools = [row["school_name"] for row in response.data["data"]]
        self.assertEqual(schools[0], "Springfield Academy")
        self.assertEqual(schools[-1], "Riverside High")

    def test_positions_are_included(self):
        response = self._list({"paginate": "false"})

        rows = {row["id"]: row for row in response.data["data"]}
        self.assertEqual(rows[str(self.ada.id)]["position_names"], ["Teacher"])
        self.assertEqual(rows[str(self.river.id)]["position_names"], [])
