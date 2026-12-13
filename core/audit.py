"""Best-effort writer for generic request audit events.

Structured business events go through ``core.utils.log_action`` inside the
same transaction as the change they describe, because a mutation and its audit
row must not disagree. The generic "every write request" trail is different:
it is high volume and losing one entry must never fail or slow down the API
response. Those events are handed to a bounded in-process queue and persisted
by a daemon thread.

``AUDIT_LOG_ASYNC`` is disabled in the testing settings so assertions see the
row immediately and the test transaction is never touched from another thread.
When the queue is full the event is dropped with a warning rather than block.
"""
import logging
import queue
import threading

from django.conf import settings
from django.db import connection

logger = logging.getLogger("skuumate.audit")


class _AuditWriter:
    def __init__(self):
        self._queue = None
        self._thread = None
        self._lock = threading.Lock()

    def submit(self, payload):
        if not getattr(settings, "AUDIT_LOG_ASYNC", True):
            self._write(payload)
            return

        pending = self._ensure_worker()
        try:
            pending.put_nowait(payload)
        except queue.Full:
            logger.warning("Audit log queue is full; dropping one event.")

    def _ensure_worker(self):
        if self._thread is not None and self._thread.is_alive():
            return self._queue

        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return self._queue

            size = int(getattr(settings, "AUDIT_LOG_QUEUE_SIZE", 1000) or 1000)
            self._queue = queue.Queue(maxsize=size)
            self._thread = threading.Thread(
                target=self._run,
                name="skuumate-audit",
                daemon=True,
            )
            self._thread.start()
        return self._queue

    def _run(self):
        while True:
            payload = self._queue.get()
            try:
                self._write(payload, close_connection=True)
            except Exception:
                logger.exception("Could not persist a generic audit log entry.")
            finally:
                self._queue.task_done()

    @staticmethod
    def _write(payload, close_connection=False):
        # Imported lazily so importing this module never requires the app
        # registry (middleware modules can be imported during setup).
        from core.models import AuditLog

        try:
            AuditLog.objects.create(**payload)
        finally:
            if close_connection:
                # Connections are thread-local; leaving one open per worker
                # thread would leak a database session for the process life.
                connection.close()


_writer = _AuditWriter()


def submit_audit_event(payload):
    """Queue (or synchronously write) one audit log row.

    ``payload`` uses model field names. Callers must not pass model instances
    that may be mutated later; pass ``actor_id`` / ``school_id`` instead.
    """
    _writer.submit(payload)
