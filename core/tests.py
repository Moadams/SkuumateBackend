import json
from unittest.mock import Mock, patch

from django.core.exceptions import ImproperlyConfigured
from django.http import HttpResponse
from django.test import TestCase, override_settings

from core.middleware import RequestSizeLimitMiddleware
from core.models import AuditLog
from core.utils import log_action, sanitize_audit_payload
from schools.models import School


class AuditRedactionTests(TestCase):
    def test_sanitize_redacts_secret_like_keys_at_every_depth(self):
        payload = {
            "password": "hunter2",
            "api_key": "abc",
            "nested": {"token": "t", "safe": 1},
            "items": [{"secret": "s", "name": "ok"}],
        }

        cleaned = sanitize_audit_payload(payload)

        self.assertEqual(cleaned["password"], "[REDACTED]")
        self.assertEqual(cleaned["api_key"], "[REDACTED]")
        self.assertEqual(cleaned["nested"]["token"], "[REDACTED]")
        self.assertEqual(cleaned["nested"]["safe"], 1)
        self.assertEqual(cleaned["items"][0]["secret"], "[REDACTED]")
        self.assertEqual(cleaned["items"][0]["name"], "ok")

    def test_log_action_never_persists_secrets(self):
        school = School.objects.create(
            name="Audit School", school_code="AUD", email="audit@example.com"
        )

        log_action(
            action=AuditLog.Action.CREATE,
            resource="Test",
            school=school,
            metadata={"password": "hunter2", "note": "visible"},
        )

        entry = AuditLog.objects.get(school=school)
        self.assertEqual(entry.metadata["password"], "[REDACTED]")
        self.assertEqual(entry.metadata["note"], "visible")


class RequestSizeLimitMiddlewareTests(TestCase):
    def _request(self, content_length):
        request = Mock()
        request.META = {"CONTENT_LENGTH": str(content_length)}
        return request

    @override_settings(MAX_REQUEST_BODY_SIZE=100)
    def test_rejects_body_over_limit(self):
        middleware = RequestSizeLimitMiddleware(lambda request: HttpResponse("ok"))

        response = middleware(self._request(101))

        self.assertEqual(response.status_code, 413)

    @override_settings(MAX_REQUEST_BODY_SIZE=100)
    def test_allows_body_within_limit(self):
        middleware = RequestSizeLimitMiddleware(lambda request: HttpResponse("ok"))

        response = middleware(self._request(100))

        self.assertEqual(response.status_code, 200)

    @override_settings(MAX_REQUEST_BODY_SIZE=0)
    def test_limit_zero_disables_the_guard(self):
        middleware = RequestSizeLimitMiddleware(lambda request: HttpResponse("ok"))

        response = middleware(self._request(10**9))

        self.assertEqual(response.status_code, 200)


class SettingsLoaderStrictnessTests(TestCase):
    def test_unknown_app_env_fails_loudly(self):
        from skuumate.settings import loader

        with patch.object(loader, "config", return_value="prod-typo"):
            with self.assertRaises(ImproperlyConfigured):
                loader.load()

    def test_blank_app_env_fails_loudly(self):
        from skuumate.settings import loader

        with patch.object(loader, "config", return_value="   "):
            with self.assertRaises(ImproperlyConfigured):
                loader.load()


class RequestLoggingMiddlewareTests(TestCase):
    def _request(self, path="/api/v1/students/"):
        from django.test import RequestFactory

        return RequestFactory().get(path)

    def test_adds_request_id_header_and_clears_context(self):
        from core.logging import get_request_id
        from core.middleware import RequestLoggingMiddleware

        middleware = RequestLoggingMiddleware(lambda request: HttpResponse("ok"))

        with self.assertLogs("skuumate.requests", level="INFO"):
            response = middleware(self._request())

        request_id = response["X-Request-ID"]
        self.assertEqual(len(request_id), 32)
        self.assertIsNone(get_request_id())

    def test_handled_500_is_logged_at_error(self):
        from core.middleware import RequestLoggingMiddleware

        middleware = RequestLoggingMiddleware(
            lambda request: HttpResponse("boom", status=500)
        )

        with self.assertLogs("skuumate.requests", level="ERROR") as captured:
            middleware(self._request())

        self.assertTrue(
            any("Server error response" in line for line in captured.output)
        )

    def test_already_logged_500_is_not_logged_twice(self):
        from core.middleware import RequestLoggingMiddleware

        def response(request):
            request._skuumate_error_logged = True
            return HttpResponse("boom", status=500)

        middleware = RequestLoggingMiddleware(response)

        with self.assertNoLogs("skuumate.requests", level="ERROR"):
            middleware(self._request())

    def test_exception_propagates_and_resets_context(self):
        from core.logging import get_request_id
        from core.middleware import RequestLoggingMiddleware

        def boom(request):
            raise RuntimeError("boom")

        middleware = RequestLoggingMiddleware(boom)

        with self.assertRaises(RuntimeError):
            middleware(self._request())
        self.assertIsNone(get_request_id())


class RequestContextFilterTests(TestCase):
    def _record(self):
        import logging

        return logging.LogRecord(
            name="test",
            level=logging.ERROR,
            pathname=__file__,
            lineno=1,
            msg="boom",
            args=(),
            exc_info=None,
        )

    def test_defaults_are_safe_to_format(self):
        from core.logging import RequestContextFilter

        record = self._record()
        RequestContextFilter().filter(record)

        self.assertEqual(record.request_id, "-")
        self.assertEqual(record.user_id, "-")
        self.assertEqual(record.school_id, "-")

    def test_request_attributes_win_over_defaults(self):
        from core.logging import RequestContextFilter

        record = self._record()
        record.request = Mock(
            request_id="abc123",
            _skuumate_user_id="user-1",
            _skuumate_school_id="school-1",
        )

        RequestContextFilter().filter(record)

        self.assertEqual(record.request_id, "abc123")
        self.assertEqual(record.user_id, "user-1")
        self.assertEqual(record.school_id, "school-1")


class ServerErrorViewTests(TestCase):
    def test_returns_json_with_request_reference(self):
        from django.test import RequestFactory

        from core.views import server_error

        request = RequestFactory().get("/api/v1/students/")
        request.request_id = "deadbeef"

        response = server_error(request)

        self.assertEqual(response.status_code, 500)
        self.assertEqual(response["X-Request-ID"], "deadbeef")
        payload = json.loads(response.content)
        self.assertFalse(payload["success"])
        self.assertIn("deadbeef", payload["message"])
        self.assertEqual(payload["errors"]["request_id"], "deadbeef")


class ExceptionLoggingTests(TestCase):
    def test_got_request_exception_marks_request_to_avoid_duplicate(self):
        from django.core.signals import got_request_exception
        from django.test import RequestFactory

        request = RequestFactory().get("/api/v1/students/")
        got_request_exception.send(sender=None, request=request)

        self.assertTrue(request._skuumate_error_logged)

    def test_handled_5xx_is_logged_with_request_reference(self):
        from rest_framework.exceptions import APIException
        from rest_framework.request import Request
        from rest_framework.test import APIRequestFactory

        from core.exceptions import custom_exception_handler

        django_request = APIRequestFactory().get("/api/v1/students/")
        django_request.request_id = "req-123"

        with self.assertLogs("skuumate.errors", level="ERROR"):
            response = custom_exception_handler(
                APIException("boom"),
                {"request": Request(django_request), "view": None},
            )

        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.data["errors"]["request_id"], "req-123")
        self.assertIn("req-123", response.data["message"])
        self.assertTrue(django_request._skuumate_error_logged)
