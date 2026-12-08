"""JWT authentication.

Tokens are verified (signature and expiry) and the user is loaded from the
database, so a revoked membership takes effect on the next request rather than
whenever the token expires.
"""

from __future__ import annotations

from rest_framework_simplejwt.authentication import JWTAuthentication

__all__ = ["AgariJWTAuthentication"]


class AgariJWTAuthentication(JWTAuthentication):
    """Verifying JWT authentication for the AGARI API.

    A soft-deleted user's token stops working at once: simplejwt loads the
    user through the default manager, which hides deleted accounts.
    """

    def authenticate(self, request):
        result = super().authenticate(request)
        if result is not None:
            result[0].record_seen()
        return result
