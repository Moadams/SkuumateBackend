import hashlib

from django.core.exceptions import ImproperlyConfigured
from rest_framework.throttling import SimpleRateThrottle

_DURATION_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


class LoginRateThrottle(SimpleRateThrottle):
    """Throttle login attempts per (client IP, submitted email).

    DRF's stock ``ScopedRateThrottle`` keys unauthenticated requests on the
    client IP alone. Behind a reverse proxy (or in a school behind one NAT
    address) that collapses every user into a single bucket, so a handful of
    attempts from the whole school locks everybody out. Keying on the pair
    keeps buckets independent per location/account: the same credentials used
    from another IP have a separate count, while users sharing an IP do not
    consume each other's budget.

    The client IP is resolved by DRF's ``get_ident``, which honours the
    ``NUM_PROXIES`` setting to read the real client from ``X-Forwarded-For``.
    """

    scope = "login"

    def parse_rate(self, rate):
        """Parse ``"<count>/<window><unit>"`` (e.g. ``"10/15sec"``).

        DRF's stock parser only reads the first character of the period, so a
        rate can only express a 1 second / minute / hour / day window. Login
        needs a short cool-down after a burst (waiting a full minute for a
        typo is what users experience as a lockout), so accept a numeric
        window as well. Plain DRF rates such as ``"10/min"`` still work.
        """
        if rate is None:
            return (None, None)

        try:
            num, period = rate.split("/")
            num_requests = int(num.strip())
        except (AttributeError, ValueError):
            raise ImproperlyConfigured(f"Invalid login throttle rate: {rate!r}.")

        period = period.strip().lower()
        index = 0
        while index < len(period) and period[index].isdigit():
            index += 1
        window = int(period[:index]) if index else 1
        unit = period[index : index + 1] or "s"

        if num_requests < 1 or window < 1 or unit not in _DURATION_UNITS:
            raise ImproperlyConfigured(f"Invalid login throttle rate: {rate!r}.")
        return (num_requests, window * _DURATION_UNITS[unit])

    def get_ident(self, request):
        """Return the client address, tolerating an empty X-Forwarded-For."""
        ident = super().get_ident(request)
        return ident or request.META.get("REMOTE_ADDR") or "unknown"

    def get_cache_key(self, request, view):
        email = ""
        try:
            data = request.data
            raw = data.get("email") if hasattr(data, "get") else ""
            email = str(raw or "").strip().lower()
        except Exception:
            # A malformed body still gets throttled; it just falls back to a
            # shared "no-email" bucket for this IP.
            email = ""

        # Hash the email so raw PII is not written into the cache backend.
        email_key = (
            hashlib.sha256(email.encode("utf-8")).hexdigest()[:16]
            if email
            else "no-email"
        )
        return self.cache_format % {
            "scope": self.scope,
            "ident": f"{self.get_ident(request)}:{email_key}",
        }
