"""Throttles for the public sign-in endpoints.

Each throttle works on a DRF request and on a plain Django request. The admin
sign-in page is a Django view, and it reuses these classes through
:func:`throttled`.

Client IPs come from DRF's ``get_ident``. It reads ``X-Forwarded-For`` and
trusts ``REST_FRAMEWORK["NUM_PROXIES"]`` hops (setting ``AGARI_NUM_PROXIES``).
If that number is wrong, every request can look as if it came from the
ingress. For that reason the per-IP limits are set well above the per-email
ones.
"""

from __future__ import annotations

from rest_framework.throttling import SimpleRateThrottle

__all__ = ["SignInLinkIPThrottle", "SignInLinkThrottle", "throttled"]


def _email_from(request) -> str:
    data = getattr(request, "data", None)
    if data is None:  # a plain Django request
        data = request.POST
    try:
        value = data.get("email") or ""
    except AttributeError:
        return ""
    return str(value).strip().lower()


class SignInLinkThrottle(SimpleRateThrottle):
    """Limit sign-in link requests per email address.

    This stops one inbox from being flooded. The rate is
    ``REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]["sign_in_link"]``.
    """

    scope = "sign_in_link"

    def get_cache_key(self, request, view):
        email = _email_from(request)
        if not email:
            return None  # nothing to count; the view answers 400
        return self.cache_format % {"scope": self.scope, "ident": email}


class SignInLinkIPThrottle(SimpleRateThrottle):
    """Limit sign-in link requests per client IP.

    This stops one client from mailing links to many addresses. The rate is
    ``DEFAULT_THROTTLE_RATES["sign_in_link_ip"]``.
    """

    scope = "sign_in_link_ip"

    def get_cache_key(self, request, view):
        return self.cache_format % {"scope": self.scope, "ident": self.get_ident(request)}


def throttled(request, *throttle_classes) -> int | None:
    """Run ``throttle_classes`` against a Django request.

    Returns the longest wait in seconds once any of them refuses, else
    ``None``.
    """
    waits = []
    for throttle_class in throttle_classes:
        throttle = throttle_class()
        if not throttle.allow_request(request, None):
            waits.append(int(throttle.wait() or 1))
    return max(waits) if waits else None
