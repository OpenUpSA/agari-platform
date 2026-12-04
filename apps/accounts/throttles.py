"""Throttles for the public account endpoints."""

from __future__ import annotations

from rest_framework.throttling import SimpleRateThrottle

__all__ = ["SignInLinkThrottle"]


class SignInLinkThrottle(SimpleRateThrottle):
    """Limit sign-in link requests per email address.

    Keyed on the address rather than the client IP: behind the ingress every
    request can arrive from the same address, and an IP limit would lock
    everybody out at once. What this stops is one inbox being flooded.
    The rate is ``REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]["sign_in_link"]``.
    """

    scope = "sign_in_link"

    def get_cache_key(self, request, view):
        data = request.data if hasattr(request, "data") else {}
        email = (data.get("email") or "").strip().lower() if isinstance(data, dict) else ""
        if not email:
            return None  # nothing to count; the view answers 400
        return self.cache_format % {"scope": self.scope, "ident": email}
