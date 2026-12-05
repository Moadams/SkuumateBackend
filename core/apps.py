from django.apps import AppConfig


class CoreConfig(AppConfig):
    name = 'core'

    def ready(self):
        # Mark requests whose traceback Django has already logged, so
        # RequestLoggingMiddleware does not write a duplicate error entry.
        from django.core.signals import got_request_exception

        from core.logging import mark_exception_request

        got_request_exception.connect(
            mark_exception_request,
            dispatch_uid="core.mark_exception_request",
        )
