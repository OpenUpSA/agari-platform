"""Invitation serialisers.

``invite_role`` and ``user_id`` are spelled that way because the React client
reads exactly those keys from ``GET /invites/project/<id>`` (they came straight
out of ``extract_invite_roles`` in the legacy helpers).
"""

from __future__ import annotations

from rest_framework import serializers

from .models import Invitation


class InvitationSerializer(serializers.ModelSerializer):
    user_id = serializers.UUIDField(source="user.pk", read_only=True, allow_null=True)
    invite_role = serializers.CharField(source="role", read_only=True)

    class Meta:
        model = Invitation
        fields = (
            "id",
            "invitation_type",
            "status",
            "user_id",
            "invite_role",
            "role",
            "email",
            "resource_id",
            "expires_at",
            "accepted_at",
            "revoked_at",
            "created_at",
        )
        read_only_fields = fields
