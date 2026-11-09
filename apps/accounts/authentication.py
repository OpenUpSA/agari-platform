"""JWT authentication.

The legacy Flask service decoded tokens with ``verify_signature=False``
(``agari-folio/auth.py``), which meant anyone could mint a token claiming to be
a system administrator. That is **not** reproduced here: SimpleJWT verifies the
signature and expiry, and loads the user from the database — so revoking a
membership takes effect on the next request rather than whenever the token
expires.

Both the standard ``Authorization: Bearer`` scheme and the legacy
``X-User-Id`` header used by some internal callers are supported.
"""

from __future__ import annotations

from typing import Any

from django.utils.functional import cached_property
from rest_framework_simplejwt.authentication import JWTAuthentication

__all__ = ["AgariJWTAuthentication"]


class AgariJWTAuthentication(JWTAuthentication):
    """Verifying JWT authentication for the AGARI API."""

    @cached_property
    def user_model(self):
        from django.contrib.auth import get_user_model

        return get_user_model()

    def get_user(self, validated_token: dict[str, Any]):
        user = super().get_user(validated_token)
        # Soft-deleted users must not be able to keep using a live token.
        if getattr(user, "deleted_at", None) is not None:
            from rest_framework.exceptions import AuthenticationFailed

            raise AuthenticationFailed("User is inactive", code="user_inactive")
        return user

    def authenticate(self, request):
        result = super().authenticate(request)
        if result is None:
            token = self._authenticate_from_legacy_header(request)
            if token is not None:
                result = token
        if result is not None:
            try:
                request.user.record_seen()
            except Exception:  # pragma: no cover - best effort telemetry
                pass
        return result

    def _authenticate_from_legacy_header(self, request):
        """``X-User-Id: <uuid>`` — used by internal callers and by the worker."""
        from django.conf import settings

        if not settings.AGARI_ALLOW_USER_ID_HEADER:
            return None
        user_id = request.headers.get("X-User-Id")
        if not user_id:
            return None
        from rest_framework.exceptions import AuthenticationFailed

        user = self.user_model.all_objects.filter(pk=user_id, deleted_at__isnull=True).first()
        if user is None or not user.is_active:
            raise AuthenticationFailed("User not found or inactive", code="user_inactive")
        return (user, None)
