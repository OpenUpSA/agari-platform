"""The permission registry must stay identical to the legacy one.

``agari-folio/permissions.py`` is the contract: the frontend, the reports and
the operators all speak these permission names, and the role strings inside are
the Keycloak role names existing tokens carry. Any drift here is a silent
privilege change, so it is asserted against the original file whenever the
legacy checkout is next to this project.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

from apps.core.enums import Role
from apps.core.permissions import (
    PERMISSIONS,
    PUBLIC_PERMISSIONS,
    as_api_payload,
    scope_for,
)

LEGACY_PATH = pathlib.Path(__file__).resolve().parents[2] / "agari-folio" / "permissions.py"

#: Permissions the registry intentionally marks as held by nobody.
EXPECTED_PUBLIC = {"view_pathogens", "view_projects"}

#: Roles the platform adds *on top of* the legacy map, and why. They are
#: appended, so the legacy roles keep their order; see ``docs/deviations.md``.
PLATFORM_ADDITIONS = {
    # The machine surface (``client_credentials``) is what mints sign-in links.
    "create_user": [str(Role.SERVICE_ACCOUNT)],
}


def _legacy_permissions() -> dict[str, list[str]]:
    """Parse ``PERMISSIONS`` out of the Flask app without importing Flask."""
    if not LEGACY_PATH.exists():
        pytest.skip(f"legacy checkout not available at {LEGACY_PATH}")
    module = ast.parse(LEGACY_PATH.read_text())
    for node in module.body:
        if isinstance(node, ast.Assign) and any(
            getattr(target, "id", None) == "PERMISSIONS" for target in node.targets
        ):
            return ast.literal_eval(node.value)
    pytest.fail("PERMISSIONS assignment not found in the legacy permissions.py")


def test_registry_matches_legacy_role_map():
    legacy = _legacy_permissions()
    payload = as_api_payload()

    assert set(payload) == set(legacy), "permission names changed"
    for name, roles in legacy.items():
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
