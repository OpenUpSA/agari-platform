"""Organisation writes that are more than a model save.

The RBAC model allows exactly one role per user per organisation, and exactly one
owner per organisation. Both invariants have to hold whether a membership is
created directly (``force_role``) or through an accepted invitation, so the
"re-role and demote the previous owner" logic lives here rather than in a view.
"""

from __future__ import annotations

from django.db import transaction

from .models import Organisation, OrganisationMembership


def add_org_member(organisation: Organisation, user, role: str) -> OrganisationMembership:
    """Create or re-role a membership, demoting any previous owner to admin."""
    with transaction.atomic():
        if role == "org-owner":
            previous_owner = organisation.owner
            if previous_owner is not None and previous_owner.pk != user.pk:
                OrganisationMembership.objects.filter(
                    organisation=organisation,
                    user=previous_owner,
                    deleted_at__isnull=True,
                ).update(role="org-admin")
            organisation.owner = user
            organisation.save(update_fields=["owner"])

        membership = OrganisationMembership.objects.filter(
            user=user, organisation=organisation, deleted_at__isnull=True
        ).first()
        if membership is None:
            membership = OrganisationMembership.objects.create(
                user=user, organisation=organisation, role=role
            )
        elif membership.role != role:
            # A user holds exactly one role per organisation, so swap it.
            membership.role = role
            membership.save(update_fields=["role"])
        if user.primary_organisation_id is None:
            user.primary_organisation = organisation
            user.save(update_fields=["primary_organisation"])
    return membership
