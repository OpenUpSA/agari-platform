"""Authentication backend for the email-identified user model.

AGARI has no passwords: people sign in through a one-time link emailed to
them (``POST /users/sign-in-link`` for the SPA, ``/admin/login/`` for the
Django admin). This backend therefore never authenticates anyone by
credentials. It is still the configured backend because Django uses it to
load a signed-in user from the session (``get_user``) and to answer
permission checks for the admin site, which it inherits from
``ModelBackend``.
"""

from __future__ import annotations

from typing import Any

from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend

__all__ = ["EmailBackend"]


class EmailBackend(ModelBackend):
    """Session and permission backend; refuses every credential login."""

    def authenticate(
        self, request, username: str | None = None, password: str | None = None, **kwargs
    ):
        return None

    def get_user(self, user_id: Any):
        user_model = get_user_model()
        user = user_model._default_manager.filter(pk=user_id).first()  # noqa: SLF001
        return user if user is not None and self.user_can_authenticate(user) else None
