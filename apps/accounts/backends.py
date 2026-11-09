"""Authentication backend for the email-identified user model.

Django's ``ModelBackend`` looks the user up with an exact match on
``USERNAME_FIELD``. Emails are stored lower-cased, so a login as
``Jane.Doe@Example.org`` would fail against ``jane.doe@example.org`` — which is
not how the legacy Keycloak realm behaved, and not what users expect. This
backend matches case-insensitively and accepts ``username`` as an alias for
``email`` (the field name Keycloak's token endpoint and the SPA used).

Password checking, the ``is_active`` gate and permission loading are inherited
from ``ModelBackend`` unchanged.
"""

from __future__ import annotations

from typing import Any

from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend

__all__ = ["EmailBackend"]


class EmailBackend(ModelBackend):
    """Authenticate by email, case-insensitively."""

    def authenticate(
        self, request, username: str | None = None, password: str | None = None, **kwargs
    ):
        username = username or kwargs.get("email")
        if username is None or password is None:
            return None

        user_model = get_user_model()
        user = (
            user_model._default_manager.filter(email__iexact=username.strip()).first()  # noqa: SLF001
            or user_model._default_manager.filter(username__iexact=username.strip()).first()  # noqa: SLF001
        )
        if user is None:
            # Run the hasher anyway so a missing account costs the same as a
            # wrong password (user-enumeration timing).
            user_model().set_password(password)
            return None

        if user.check_password(password) and self.user_can_authenticate(user):
            return user
        return None

    def get_user(self, user_id: Any):
        user_model = get_user_model()
        return user_model._default_manager.filter(pk=user_id).first()  # noqa: SLF001
