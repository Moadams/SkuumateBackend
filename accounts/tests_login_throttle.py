from unittest.mock import patch

from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, override_settings
from rest_framework.test import APITestCase

from accounts.models import User
from accounts.throttles import LoginRateThrottle
from schools.models import School

LOGIN_URL = "/api/v1/auth/login/"
CACHE_SETTINGS = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "login-throttle-tests",
    }
}


class LoginRateThrottleParseRateTests(SimpleTestCase):
    def test_accepts_short_numeric_window(self):
        self.assertEqual(LoginRateThrottle().parse_rate("10/15sec"), (10, 15))

    def test_accepts_standard_drf_rates(self):
        self.assertEqual(LoginRateThrottle().parse_rate("10/min"), (10, 60))
        self.assertEqual(LoginRateThrottle().parse_rate("100/hour"), (100, 3600))

    def test_rejects_malformed_rate(self):
        with self.assertRaises(ImproperlyConfigured):
            LoginRateThrottle().parse_rate("ten/min")
        with self.assertRaises(ImproperlyConfigured):
            LoginRateThrottle().parse_rate("10/fortnight")


@override_settings(CACHES=CACHE_SETTINGS)
class LoginThrottleAPITests(APITestCase):
    """The login throttle must be scoped to (client IP, email), never global."""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.school = School.objects.create(
            name="Throttle School",
            school_code="THR",
            email="throttle@example.com",
        )
        self.user = User.objects.create_user(
            email="user@example.com",
            password="correct-password",
            first_name="Test",
            last_name="User",
            role=User.Role.ADMIN,
            school=self.school,
        )
        # Two attempts per window keeps the test fast and deterministic.
        patcher = patch.object(LoginRateThrottle, "get_rate", return_value="2/60sec")
        patcher.start()
        self.addCleanup(patcher.stop)

    def _login(self, *, email="user@example.com", password="wrong", ip="203.0.113.10", **extra):
        return self.client.post(
            LOGIN_URL,
            {"email": email, "password": password},
            format="json",
            REMOTE_ADDR=ip,
            **extra,
        )

    def test_same_ip_and_email_is_throttled(self):
        self.assertEqual(self._login().status_code, 400)
        self.assertEqual(self._login().status_code, 400)
        self.assertEqual(self._login().status_code, 429)

    def test_different_email_on_same_ip_has_its_own_budget(self):
        self.assertEqual(self._login(email="one@example.com").status_code, 400)
        self.assertEqual(self._login(email="one@example.com").status_code, 400)
        # Exhausting one account must not lock other accounts on the same
        # network (e.g. a school staff room behind one NAT address).
        self.assertEqual(self._login(email="two@example.com").status_code, 400)

    def test_same_credentials_from_another_ip_has_its_own_budget(self):
        self.assertEqual(self._login(ip="198.51.100.10").status_code, 400)
        self.assertEqual(self._login(ip="198.51.100.10").status_code, 400)
        self.assertEqual(self._login(ip="198.51.100.10").status_code, 429)
        # Same credentials, different location: counts are independent.
        self.assertEqual(self._login(ip="198.51.100.20").status_code, 400)

    def test_uses_forwarded_client_ip_behind_proxy(self):
        self.assertEqual(
            self._login(ip="10.0.0.1", HTTP_X_FORWARDED_FOR="198.51.100.30").status_code,
            400,
        )
        self.assertEqual(
            self._login(ip="10.0.0.1", HTTP_X_FORWARDED_FOR="198.51.100.30").status_code,
            400,
        )
        self.assertEqual(
            self._login(ip="10.0.0.1", HTTP_X_FORWARDED_FOR="198.51.100.30").status_code,
            429,
        )
        # A different forwarded client on the same proxy is a separate bucket.
        self.assertEqual(
            self._login(ip="10.0.0.1", HTTP_X_FORWARDED_FOR="198.51.100.40").status_code,
            400,
        )

    def test_successful_login_is_not_rejected(self):
        response = self._login(password="correct-password")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["success"])
