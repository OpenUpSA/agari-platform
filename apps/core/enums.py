"""Domain enumerations shared across the platform.

Role identifiers deliberately keep the legacy Keycloak spelling
(``agari-org-owner``, ``attr-project-admin``, ...) because they are part of the
public API contract: ``GET /info/permissions`` returns the permission registry
verbatim and the React client maps over those strings.
"""

from __future__ import annotations

from enum import StrEnum

from django.db import models


class Privacy(models.TextChoices):
    PUBLIC = "public", "Public"
    SEMI_PRIVATE = "semi-private", "Semi-private"
    PRIVATE = "private", "Private"


class SharingPolicy(models.TextChoices):
    PUBLIC = "public", "Public"
    SEMI_PRIVATE = "semi-private", "Semi-private"
    PRIVATE = "private", "Private"


class OrgRole(models.TextChoices):
    """Roles a user can hold *within one organisation*.

    The values are the strings the legacy API used in request bodies and that
    the React client still sends (``role: "org-admin"``); ``Role.from_org_role``
    maps them to the legacy ``agari-org-*`` role identifiers.
    """

    OWNER = "org-owner", "Owner"
    ADMIN = "org-admin", "Admin"
    CONTRIBUTOR = "org-contributor", "Contributor"
    VIEWER = "org-viewer", "Viewer"
    #: Retained for API compatibility: a project-only collaborator used to be
    #: tagged with this org role so they could see the owning organisation.
    #: Project memberships make that unnecessary now, and it grants nothing.
    PARTIAL = "org-partial", "Partial member"


class ProjectRole(models.TextChoices):
    """Roles a user can hold *within one project*.

    These strings double as the legacy Keycloak attribute names
    (``project-admin: [<project id>]``) that ``/info/whoami`` re-emits.
    """

    ADMIN = "project-admin", "Admin"
    CONTRIBUTOR = "project-contributor", "Contributor"
    VIEWER = "project-viewer", "Viewer"


#: Human labels written into the activity log. Verbatim from the legacy
#: ``PROJECT_ROLE_MAPPING`` / ``ORG_ROLE_MAPPING`` in ``helpers.py`` — including
#: the lower-case ``viewer``, which the client already renders today.
PROJECT_ROLE_LABELS: dict[str, str] = {
    ProjectRole.ADMIN: "Admin",
    ProjectRole.CONTRIBUTOR: "Contributor",
    ProjectRole.VIEWER: "Viewer",
}

ORG_ROLE_LABELS: dict[str, str] = {
    OrgRole.OWNER: "Owner",
    OrgRole.ADMIN: "Admin",
    OrgRole.CONTRIBUTOR: "Contributor",
    OrgRole.VIEWER: "viewer",
    OrgRole.PARTIAL: "Partial member",
}


def project_role_label(role: str) -> str:
    return PROJECT_ROLE_LABELS.get(role, role)


def org_role_label(role: str) -> str:
    return ORG_ROLE_LABELS.get(role, role)


class Role(StrEnum):
    """Role identifiers as used by the permission registry.

    These are the strings the legacy system emitted, kept for API parity.
    """

    SYSTEM_ADMIN = "system-admin"

    #: Held by the service account a ``client_credentials`` token signs in as.
    SERVICE_ACCOUNT = "agari-service-account"

    ORG_OWNER = "agari-org-owner"
    ORG_ADMIN = "agari-org-admin"
    ORG_CONTRIBUTOR = "agari-org-contributor"
    ORG_VIEWER = "agari-org-viewer"

    PROJECT_ADMIN = "attr-project-admin"
    PROJECT_CONTRIBUTOR = "attr-project-contributor"
    PROJECT_VIEWER = "attr-project-viewer"

    @classmethod
    def from_org_role(cls, role: OrgRole | str) -> Role | None:
        return {
            OrgRole.OWNER: cls.ORG_OWNER,
            OrgRole.ADMIN: cls.ORG_ADMIN,
            OrgRole.CONTRIBUTOR: cls.ORG_CONTRIBUTOR,
            OrgRole.VIEWER: cls.ORG_VIEWER,
        }.get(OrgRole(role))

    @classmethod
    def from_project_role(cls, role: ProjectRole | str) -> Role:
        return {
            ProjectRole.ADMIN: cls.PROJECT_ADMIN,
            ProjectRole.CONTRIBUTOR: cls.PROJECT_CONTRIBUTOR,
            ProjectRole.VIEWER: cls.PROJECT_VIEWER,
        }[ProjectRole(role)]


ORG_ROLES: frozenset[Role] = frozenset(
    {Role.ORG_OWNER, Role.ORG_ADMIN, Role.ORG_CONTRIBUTOR, Role.ORG_VIEWER}
)
PROJECT_ROLES: frozenset[Role] = frozenset(
    {Role.PROJECT_ADMIN, Role.PROJECT_CONTRIBUTOR, Role.PROJECT_VIEWER}
)

#: The same two sets as plain strings. Role keys travel as text (API payloads,
#: group names), so the engine needs string membership tests as well.
ORG_ROLE_KEYS: frozenset[str] = frozenset(str(role) for role in ORG_ROLES)
PROJECT_ROLE_KEYS: frozenset[str] = frozenset(str(role) for role in PROJECT_ROLES)

#: Membership value -> role identifier: the inverse of :meth:`Role.from_org_role`
#: and :meth:`Role.from_project_role`. Used wherever an identifier has to be
#: traced back to the membership rows that grant it.
ORG_ROLE_TO_IDENTIFIER: dict[str, str] = {
    OrgRole.OWNER: str(Role.ORG_OWNER),
    OrgRole.ADMIN: str(Role.ORG_ADMIN),
    OrgRole.CONTRIBUTOR: str(Role.ORG_CONTRIBUTOR),
    OrgRole.VIEWER: str(Role.ORG_VIEWER),
}
PROJECT_ROLE_TO_IDENTIFIER: dict[str, str] = {
    ProjectRole.ADMIN: str(Role.PROJECT_ADMIN),
    ProjectRole.CONTRIBUTOR: str(Role.PROJECT_CONTRIBUTOR),
    ProjectRole.VIEWER: str(Role.PROJECT_VIEWER),
}

#: The inverses: role identifier -> membership value. Anything that has to point
#: an operator at the memberships holding a role (the admin links to the filtered
#: membership changelists) needs this direction.
ORG_IDENTIFIER_TO_MEMBERSHIP: dict[str, str] = {
    identifier: membership for membership, identifier in ORG_ROLE_TO_IDENTIFIER.items()
}
PROJECT_IDENTIFIER_TO_MEMBERSHIP: dict[str, str] = {
    identifier: membership for membership, identifier in PROJECT_ROLE_TO_IDENTIFIER.items()
}


class SubmissionStatus(models.TextChoices):
    DRAFT = "draft", "Draft"
    VALIDATING = "validating", "Validating"
    VALIDATED = "validated", "Validated"
    ERROR = "error", "Error"
    FINALISED = "finalised", "Finalised"
    PUBLISHED = "published", "Published"


class IsolateStatus(models.TextChoices):
    """Workflow state of a single isolate.

    Sequence-check failures keep ``status="error"`` and carry the reason in
    ``seq_error`` rather than in ``error``, exactly as the legacy service did:
    the React client distinguishes the two by which column is populated.
    """

    PENDING = "pending", "Pending"
    VALIDATED = "validated", "Validated"
    ERROR = "error", "Error"
    PUBLISHED = "published", "Published"


class FileType(models.TextChoices):
    TSV = "tsv", "TSV"
    FASTA = "fasta", "FASTA"


class ActivityType(models.TextChoices):
    """Values for ``ActivityLog.log_type``.

    Free text in the database: the legacy service wrote the strings below from
    ``app.py``, and existing rows must keep rendering, so the field carries these
    as *choices* rather than as a constraint.
    """

    # Organisation events
    ORG_USER_ADDED = "org_user_added", "Organisation member added"
    ORG_USER_INVITED = "org_user_invited", "Organisation invitation sent"
    ORG_USER_ACCEPTED = "org_user_accepted", "Organisation invitation accepted"
    ORG_OWNER_CHANGED = "org_owner_changed", "Organisation ownership changed"
    # Project events
    PROJECT_CREATED = "project_created", "Project created"
    PROJECT_PRIVACY = "project_privacy", "Project privacy changed"
    PROJECT_DELETED = "project_deleted", "Project deleted"
    PROJECT_OVERWRITE = "project_overwrite", "Project overwritten"
    PROJECT_USER_DELETED = "project_user_deleted", "Project member removed"
    USER_ADDED = "user_added", "Project member added"
    USER_INVITED = "user_invited", "Project invitation sent"
    USER_ACCEPTED = "user_accepted", "Project invitation accepted"
    # Submission events
    SUBMISSION_CREATED = "submission_created", "Submission created"
    SUBMISSION_VALIDATED = "submission_validated", "Submission validated"
    SUBMISSION_PUBLISHED = "submission_published", "Submission published"
    SUBMISSION_UNPUBLISHED = "submission_unpublished", "Submission unpublished"
    FILE_UPLOADED = "file_uploaded", "File uploaded"
    # User and data events
    USER_EMAIL_CHANGED = "user_email_changed", "Email address changed"
    DATA_DOWNLOAD = "data_download", "Data downloaded"
    # Invitation lifecycle (the legacy app had no way to record these)
    INVITATION_REVOKED = "invitation_revoked", "Invitation revoked"


class InvitationType(models.TextChoices):
    ORGANISATION = "organisation", "Organisation"
    PROJECT = "project", "Project"
    EMAIL_CHANGE = "email_change", "Email change"
    #: A one-time sign-in link, replacing the Keycloak magic-link extension.
    LOGIN = "login", "Sign-in link"


class InvitationStatus(models.TextChoices):
    PENDING = "pending", "Pending"
    ACCEPTED = "accepted", "Accepted"
    REVOKED = "revoked", "Revoked"
    EXPIRED = "expired", "Expired"
