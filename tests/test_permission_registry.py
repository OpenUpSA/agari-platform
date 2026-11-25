"""The permission registry must stay identical to the legacy one.

The permission names are the contract: the frontend, the reports and the
operators all speak them, and the role strings inside are the Keycloak role
names existing tokens carry. Any drift here is a silent privilege change, so the
legacy map is frozen into ``LEGACY_PERMISSIONS`` below and compared on every
run — no checkout of the old service required.
"""

from __future__ import annotations

import pytest

from apps.core.enums import Role
from apps.core.permissions import (
    PERMISSIONS,
    PUBLIC_PERMISSIONS,
    as_api_payload,
    scope_for,
)

#: Permissions the registry intentionally marks as held by nobody.
EXPECTED_PUBLIC = {"view_pathogens", "view_projects"}

#: Roles the platform adds *on top of* the legacy map, and why. They are
#: appended, so the legacy roles keep their order.
PLATFORM_ADDITIONS = {
    # The machine surface (``client_credentials``) is what mints sign-in links.
    "create_user": [str(Role.SERVICE_ACCOUNT)],
}


#: ``agari-folio/permissions.py:PERMISSIONS`` as it stood when the Django
#: registry took over. The role strings are the Keycloak role names that
#: existing tokens carry, so their spelling *and* their order are contract.
LEGACY_PERMISSIONS = {
    "system_admin_access": ["system-admin"],
    "create_user": ["system-admin", "agari-org-owner", "agari-org-admin"],
    "manage_users": ["system-admin", "agari-org-owner", "agari-org-admin"],
    "view_users": ["system-admin", "agari-org-owner", "agari-org-admin"],
    "create_org": ["system-admin"],
    "delete_org": ["system-admin"],
    "manage_org_settings": ["system-admin", "agari-org-owner", "agari-org-admin"],
    "add_org_members": ["system-admin", "agari-org-owner", "agari-org-admin"],
    "remove_org_members": ["system-admin", "agari-org-owner", "agari-org-admin"],
    "change_org_member_roles": ["system-admin", "agari-org-owner", "agari-org-admin"],
    "view_org_members": ["system-admin", "agari-org-owner", "agari-org-admin"],
    "change_org_owner": ["system-admin", "agari-org-owner"],
    "create_pathogen": ["system-admin"],
    "edit_pathogen": ["system-admin"],
    "delete_pathogen": ["system-admin"],
    "view_pathogens": [],
    "create_project": ["system-admin", "agari-org-owner", "agari-org-admin"],
    "edit_projects": ["system-admin", "agari-org-owner", "agari-org-admin"],
    "delete_projects": ["system-admin", "agari-org-owner", "agari-org-admin"],
    "view_projects": [],
    "view_project_users": [
        "system-admin",
        "agari-org-owner",
        "agari-org-admin",
        "attr-project-admin",
    ],
    "manage_project_users": [
        "system-admin",
        "agari-org-owner",
        "agari-org-admin",
        "attr-project-admin",
    ],
    "view_project_submissions": [
        "system-admin",
        "agari-org-owner",
        "agari-org-admin",
        "agari-org-viewer",
        "attr-project-admin",
        "attr-project-contributor",
        "attr-project-viewer",
    ],
    "view_studies": [
        "system-admin",
        "agari-org-owner",
        "agari-org-admin",
        "agari-org-contributor",
        "agari-org-viewer",
        "attr-project-admin",
        "attr-project-contributor",
        "attr-project-viewer",
    ],
    "create_study": [
        "system-admin",
        "agari-org-owner",
        "agari-org-admin",
        "attr-project-admin",
        "attr-project-contributor",
    ],
    "edit_study": [
        "system-admin",
        "agari-org-owner",
        "agari-org-admin",
        "attr-project-admin",
        "attr-project-contributor",
    ],
    "delete_study": [
        "system-admin",
        "agari-org-owner",
        "agari-org-admin",
        "attr-project-admin",
        "attr-project-contributor",
    ],
    "list_study_users": [
        "system-admin",
        "agari-org-owner",
        "agari-org-admin",
        "attr-project-admin",
    ],
    "manage_study_users": [
        "system-admin",
        "agari-org-owner",
        "agari-org-admin",
        "attr-project-admin",
    ],
    "submit_to_study": [
        "system-admin",
        "agari-org-owner",
        "agari-org-admin",
        "agari-org-contributor",
        "attr-project-admin",
        "attr-project-contributor",
    ],
    "upload_analysis": [
        "system-admin",
        "agari-org-owner",
        "agari-org-admin",
        "agari-org-contributor",
        "attr-project-admin",
        "attr-project-contributor",
    ],
    "upload_submission": [
        "system-admin",
        "agari-org-owner",
        "agari-org-admin",
        "agari-org-contributor",
        "attr-project-admin",
        "attr-project-contributor",
    ],
    "publish_submission": [
        "system-admin",
        "agari-org-owner",
        "agari-org-admin",
        "agari-org-contributor",
        "attr-project-admin",
        "attr-project-contributor",
    ],
    "unpublish_submission": [
        "system-admin",
        "agari-org-owner",
        "agari-org-admin",
        "agari-org-contributor",
        "attr-project-admin",
        "attr-project-contributor",
    ],
    "download_isolates": [
        "system-admin",
        "agari-org-owner",
        "agari-org-admin",
        "agari-org-contributor",
        "agari-org-viewer",
        "attr-project-admin",
        "attr-project-contributor",
        "attr-project-viewer",
    ],
    "view_activity_log": [
        "system-admin",
        "agari-org-owner",
        "agari-org-admin",
        "attr-project-admin",
    ],
}


def test_registry_matches_legacy_role_map():
    payload = as_api_payload()

    assert set(payload) == set(LEGACY_PERMISSIONS), "permission names changed"
    for name, roles in LEGACY_PERMISSIONS.items():
        expected = list(roles) + PLATFORM_ADDITIONS.get(name, [])
        assert payload[name] == expected, f"roles for {name} changed"


def test_registry_is_the_documented_size():
    assert len(PERMISSIONS) == 36


def test_registry_values_are_role_enums():
    for name, roles in PERMISSIONS.items():
        for role in roles:
            assert isinstance(role, Role), f"{name} references a non-role value {role!r}"


def test_role_identifiers_keep_legacy_spelling():
    # These strings travel in tokens and API payloads; renaming one would log
    # every existing user out of their permissions.
    assert as_api_payload()["system_admin_access"] == ["system-admin"]
    # ``agari-service-account`` is the platform's own addition — the client
    # credentials surface has to be able to create users. The legacy roles keep
    # their original order ahead of it.
    assert as_api_payload()["create_user"] == [
        "system-admin",
        "agari-org-owner",
        "agari-org-admin",
        "agari-service-account",
    ]
    assert as_api_payload()["view_project_users"] == [
        "system-admin",
        "agari-org-owner",
        "agari-org-admin",
        "attr-project-admin",
    ]


def test_public_permissions_match_the_registry():
    assert PUBLIC_PERMISSIONS == EXPECTED_PUBLIC


def test_admin_permissions_are_system_admin_only():
    for name in (
        "create_org",
        "delete_org",
        "create_pathogen",
        "edit_pathogen",
        "delete_pathogen",
    ):
        assert PERMISSIONS[name] == (Role.SYSTEM_ADMIN,)


@pytest.mark.parametrize(
    ("permission", "expected"),
    [
        ("system_admin_access", "global"),
        ("create_org", "global"),
        ("view_pathogens", "global"),
        ("view_org_members", "organisation"),
        ("manage_org_settings", "organisation"),
        ("upload_submission", "project"),
        ("view_project_submissions", "project"),
    ],
)
def test_scope_derivation(permission, expected):
    assert str(scope_for(permission)) == expected
