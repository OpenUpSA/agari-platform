"""Invitations, magic links and email-change confirmations.

The legacy system had no invitation model at all: a token was
``md5(f"{user_id}{resource_id}")`` stored as a temporary Keycloak user attribute
(``invite_token``, ``invite_project_id``, ``invite_role_<project_id>``,
``invite_org_token``, ...) and removed again on acceptance. That is why an
invitation could not be listed, expired, or audited, and why removing a user
from Keycloak silently destroyed their pending invites.

Here an invitation is a row. The token is still an opaque hex string so the
accept endpoints and the React routes are unchanged, but it is now generated
with :func:`secrets.token_urlsafe`, stored hashed, given an expiry, and can be
revoked and listed.

``Invitation.accepted_at`` is what replaces "delete the attribute": acceptance
consumes the row and the ``InvitationStatus`` moves to ``accepted``, so an
invite can never be replayed.

Security note: the legacy ``GET``/``DELETE /invites/...`` listing endpoints had
**no authentication decorator at all** — anyone could list, and revoke,
pending invitations for any project by guessing a project id. These endpoints
now require authentication and the matching permission; the accept endpoints
stay public, because possession of the token is the authority there.
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.enums import InvitationStatus, InvitationType
from apps.core.models import TimeStampedModel, UUIDModel

#: Tokens are single-use and short lived; the legacy ones never expired.
DEFAULT_INVITATION_TTL_DAYS = 14


def generate_token() -> str:
    """A URL-safe, unguessable token (``secrets``, not ``md5``)."""
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    """Tokens are stored hashed, so a database dump cannot be replayed."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def default_expiry():
    return timezone.now() + timedelta(days=DEFAULT_INVITATION_TTL_DAYS)


class InvitationQuerySet(models.QuerySet):
    def pending(self):
        return self.filter(status=InvitationStatus.PENDING, expires_at__gt=timezone.now())

    def expired(self):
        return self.filter(status=InvitationStatus.PENDING, expires_at__lte=timezone.now())

    def for_resource(self, resource_id):
        return self.filter(resource_id=resource_id)


class Invitation(UUIDModel, TimeStampedModel):
    invitation_type = models.CharField(max_length=32, choices=InvitationType.choices)
    #: SHA-256 of the token handed to the user. Never rendered anywhere.
    token_hash = models.CharField(max_length=64, unique=True, db_index=True)
    status = models.CharField(
        max_length=16, choices=InvitationStatus.choices, default=InvitationStatus.PENDING
    )

    email = models.EmailField(blank=True, default="")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="invitations",
        help_text=_("Invitee. Null for a magic link to an address we do not know yet."),
    )
    #: Organisation or project id, depending on ``invitation_type``.
    resource_id = models.UUIDField(null=True, blank=True, db_index=True)
    role = models.CharField(max_length=50, blank=True, default="")
    #: For ``email_change``: the address the user asked to move to.
    new_email = models.EmailField(blank=True, default="")
    #: For ownership transfer: who to restore if the invite is revoked.
    metadata = models.JSONField(null=True, blank=True)

    invited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="sent_invitations",
    )
    expires_at = models.DateTimeField(default=default_expiry, db_index=True)
    accepted_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    objects = InvitationQuerySet.as_manager()

    class Meta:
        verbose_name = _("invitation")
        verbose_name_plural = _("invitations")
        ordering = ("-created_at",)
        indexes = [
            models.Index(fields=["resource_id", "invitation_type"], name="invite_resource_idx"),
            models.Index(fields=["status", "expires_at"], name="invite_status_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.invitation_type} invite ({self.status})"

    # -- state ------------------------------------------------------------
    @property
    def is_pending(self) -> bool:
        return self.status == InvitationStatus.PENDING and self.expires_at > timezone.now()

    @property
    def is_expired(self) -> bool:
        return self.status == InvitationStatus.PENDING and self.expires_at <= timezone.now()

    def mark_accepted(self) -> None:
        self.status = InvitationStatus.ACCEPTED
        self.accepted_at = timezone.now()
        self.save(update_fields=["status", "accepted_at", "updated_at"])

    def revoke(self) -> None:
        self.status = InvitationStatus.REVOKED
        self.revoked_at = timezone.now()
        self.save(update_fields=["status", "revoked_at", "updated_at"])

    def expire(self) -> None:
        self.status = InvitationStatus.EXPIRED
        self.save(update_fields=["status", "updated_at"])

    @classmethod
    def find_by_token(cls, token: str, *, invitation_type: str | None = None):
        """Look a live invitation up by its raw token."""
        queryset = cls.objects.filter(token_hash=hash_token(token))
        if invitation_type:
            queryset = queryset.filter(invitation_type=invitation_type)
        return queryset.first()
