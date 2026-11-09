"""Unfold admin for invitations.

The legacy system could not show a pending invitation because there was no
invitation row — the token lived in a user attribute. Here an operator can see
what is outstanding, revoke it, and re-send it. Tokens are stored hashed, so the
admin can never display the original link; "resend" issues a fresh one instead.
"""

from __future__ import annotations

from django.contrib import admin, messages
from django.utils import timezone
from django.utils.html import format_html
from unfold.admin import ModelAdmin
from unfold.contrib.filters.admin import ChoicesDropdownFilter, RangeDateFilter
from unfold.decorators import action, display

from apps.activity.services import log_event
from apps.core.enums import ActivityType, InvitationStatus

from .models import Invitation


@admin.register(Invitation)
class InvitationAdmin(ModelAdmin):
    list_display = (
        "created_at",
        "invitation_type_badge",
        "invitee",
        "resource_id",
        "role",
        "status_badge",
        "expires_at",
    )
    list_filter = (
        ("invitation_type", ChoicesDropdownFilter),
        ("status", ChoicesDropdownFilter),
        ("created_at", RangeDateFilter),
    )
    search_fields = ("email", "user__email", "resource_id", "id")
    list_select_related = ("user", "invited_by")
    ordering = ("-created_at",)
    date_hierarchy = "created_at"
    readonly_fields = (
        "id",
        "invitation_type",
        "status",
        "token_hash",
        "user",
        "email",
        "resource_id",
        "role",
        "new_email",
        "invited_by",
        "created_at",
        "updated_at",
        "expires_at",
        "accepted_at",
        "revoked_at",
    )
    actions = ("revoke_invitations", "expire_stale_invitations")

    def has_add_permission(self, request) -> bool:
        return False

    def get_fields(self, request, obj=None):
        return list(self.readonly_fields)

    @display(description="Type", ordering="invitation_type")
    def invitation_type_badge(self, obj):
        return obj.get_invitation_type_display()

    @display(description="Invitee")
    def invitee(self, obj):
        if obj.user_id:
            return format_html(
                '<a href="/admin/accounts/user/{}/change/">{}</a>',
                obj.user_id,
                obj.user.email,
            )
        return obj.email or "—"

    @display(description="Status", ordering="status", label=True)
    def status_badge(self, obj):
        colours = {
            InvitationStatus.PENDING: "warning",
            InvitationStatus.ACCEPTED: "success",
            InvitationStatus.REVOKED: "info",
            InvitationStatus.EXPIRED: "danger",
        }
        label = obj.get_status_display()
        if obj.is_expired:
            label = f"{label} (expired)"
        return label, colours.get(obj.status, "info")

    @action(description="Revoke selected invitations")
    def revoke_invitations(self, request, queryset):
        revoked = 0
        for invitation in queryset.filter(status=InvitationStatus.PENDING):
            invitation.revoke()
            log_event(
                ActivityType.INVITATION_REVOKED,
                invitation.resource_id,
                {
                    "invitation_id": str(invitation.pk),
                    "invitation_type": invitation.invitation_type,
                    "email": invitation.email,
                },
                user=request.user,
            )
            revoked += 1
        self.message_user(request, f"{revoked} invitation(s) revoked", messages.SUCCESS)

    @action(description="Mark stale invitations as expired")
    def expire_stale_invitations(self, request, queryset):
        stale = queryset.filter(status=InvitationStatus.PENDING, expires_at__lte=timezone.now())
        count = stale.count()
        for invitation in stale:
            invitation.expire()
        self.message_user(request, f"{count} invitation(s) marked expired", messages.SUCCESS)
