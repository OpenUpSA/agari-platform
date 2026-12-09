"""The HTTP surface must match the legacy Flask service.

This is the test that protects the React client: every path the legacy service
exposed has to resolve here, unless it was deliberately renamed (see
``RENAMED_ROUTES``). Those routes were parsed out of ``agari-folio/app.py`` once
and frozen into ``LEGACY_ROUTES`` below, so the suite no longer needs that
checkout beside it — the contract is readable in this file, and a dropped
endpoint still fails.
"""

from __future__ import annotations

import uuid

import pytest
from django.urls import Resolver404, resolve

UUID_VALUE = uuid.UUID("00000000-0000-4000-8000-000000000001")

#: Placeholder name (canonical, without a ``_id`` suffix) -> concrete value.
SAMPLE_VALUES = {
    "project": str(UUID_VALUE),
    "pathogen": str(UUID_VALUE),
    "schema": str(UUID_VALUE),
    "submission": str(UUID_VALUE),
    "isolate": str(UUID_VALUE),
    "resource": str(UUID_VALUE),
    "file": str(UUID_VALUE),
    "user": str(UUID_VALUE),
    "org": str(UUID_VALUE),
    "token": "invite-token",
    "job": "1",
}

#: Endpoints that exist here and had no legacy equivalent. Anything not listed
#: here must be traceable to a legacy route.
ADDITIVE_PATHS = {
    "users/sign-in-link",  # the login screen's "email me a link"
    "admin/sign-in",  # spends an admin sign-in link (there are no passwords)
    "invites/login/<token>/accept",  # replaces the Keycloak login-by-invite flow
    "admin/search/",  # Unfold's search endpoint
    "docs/",
    "redoc/",
    "api/schema/",
    "info/permissions/meta",
    "projects/<project>/members/<user>",
    "organisations/<org>/members/<user>",
    "users/<user>/roles",
}

#: The full inventory of application paths, frozen.
FROZEN_PATHS = {
    # info
    "info/health",
    "info/health/db",
    "info/permissions",
    "info/permissions/meta",
    "info/permissions/check",
    "info/whoami",
    "info/userid",
    # pathogens / schemas
    "pathogens/",
    "pathogens/<pathogen>",
    "pathogens/<pathogen>/restore",
    "schemas/",
    "schemas/<schema>",
    # users
    "users/",
    "users/<user>",
    "users/<user>/hard-delete",
    "users/<user>/roles",
    "users/sign-in-link",
    "users/refresh-token",
    "users/email",
    # organisations
    "organisations/",
    "organisations/members",
    "organisations/<org>",
    "organisations/<org>/members",
    "organisations/<org>/members/<user>",
    "organisations/<org>/owner",
    # projects
    "projects/",
    "projects/<project>",
    "projects/<project>/restore",
    "projects/<project>/users",
    "projects/<project>/users/<user>",
    "projects/<project>/members/<user>",
    # submissions
    "projects/<project>/submissions",
    "projects/<project>/submissions/<submission>",
    "projects/<project>/submissions/<submission>/isolates",
    "projects/<project>/submissions/<submission>/isolates/<isolate>",
    "projects/<project>/submissions/<submission>/files",
    "projects/<project>/submissions/<submission>/files/<file>",
    "projects/<project>/submissions/<submission>/overwrite",
    "projects/<project>/submissions/<submission>/validate",
    "projects/<project>/submissions/<submission>/publish",
    "projects/<project>/submissions/<submission>/unpublish",
    # downloads
    "download/isolates",
    "download/query",
    # search
    "search/",
    "search/reindex",
    "search/reindex/<submission>",
    # invites
    "invites/project/<project>",
    "invites/project/<project>/<user>",
    "invites/organisation/<org>",
    "invites/organisation/<org>/<user>",
    "invites/project/<token>/accept",
    "invites/organisation/<token>/accept",
    "invites/email/<token>/confirm",
    "invites/login/<token>/accept",
    # activity log
    "activity-log/<resource>",
    # admin API
    "admin/stats",
    "admin/jobs",
    "admin/jobs/<job>",
}


def _concrete(path: str) -> str:
    """Substitute a usable value for every ``<placeholder>`` in ``path``."""
    concrete = "/" + path
    for name, value in SAMPLE_VALUES.items():
        concrete = concrete.replace(f"<{name}>", value)
    assert "<" not in concrete, f"unknown placeholder in {path}"
    return concrete


#: The 49 paths ``agari-folio`` exposed, parsed out of its ``app.py`` once and
#: frozen here. Kept apart from ``FROZEN_PATHS`` (which also holds the endpoints
#: this project adds) so the legacy contract stays readable on its own.
LEGACY_ROUTES = frozenset(
    {
        "activity-log/<resource>",
        "admin/jobs",
        "admin/jobs/<job>",
        "admin/stats",
        "download/isolates",
        "download/query",
        "info/health",
        "info/health/db",
        "info/permissions",
        "info/permissions/check",
        "info/userid",
        "info/whoami",
        "invites/email/<token>/confirm",
        "invites/organisation/<org>",
        "invites/organisation/<token>/accept",
        "invites/project/<project>",
        "invites/project/<token>/accept",
        "organisations/",
        "organisations/<org>",
        "organisations/<org>/members",
        "organisations/<org>/owner",
        "organisations/members",
        "pathogens/",
        "pathogens/<pathogen>",
        "pathogens/<pathogen>/restore",
        "projects/",
        "projects/<project>",
        "projects/<project>/restore",
        "projects/<project>/submissions/<submission>/files2/<file>",
        "projects/<project>/submissions/<submission>/isolates",
        "projects/<project>/submissions/<submission>/isolates/<isolate>",
        "projects/<project>/submissions/<submission>/overwrite",
        "projects/<project>/submissions/<submission>/publish2",
        "projects/<project>/submissions/<submission>/unpublish2",
        "projects/<project>/submissions/<submission>/upload2",
        "projects/<project>/submissions/<submission>/validate2",
        "projects/<project>/submissions2",
        "projects/<project>/submissions2/<submission>",
        "projects/<project>/users",
        "projects/<project>/users/<user>",
        "schemas/",
        "schemas/<schema>",
        "search/",
        "search/reindex",
        "users/",
        "users/<user>",
        "users/<user>/hard-delete",
        "users/email",
        "users/refresh-token",
    }
)


#: Legacy submission paths that were renamed: the ``2`` spellings, mapped to the
#: plain path that replaced them. Nothing calls the old spellings any more; they
#: are kept for one release so a browser on the previous SPA build keeps working.
RENAMED_ROUTES = {
    "projects/<project>/submissions2": "projects/<project>/submissions",
    "projects/<project>/submissions2/<submission>": "projects/<project>/submissions/<submission>",
    "projects/<project>/submissions/<submission>/upload2": "projects/<project>/submissions/<submission>/files",
    "projects/<project>/submissions/<submission>/files2/<file>": (
        "projects/<project>/submissions/<submission>/files/<file>"
    ),
    "projects/<project>/submissions/<submission>/validate2": "projects/<project>/submissions/<submission>/validate",
    "projects/<project>/submissions/<submission>/publish2": "projects/<project>/submissions/<submission>/publish",
    "projects/<project>/submissions/<submission>/unpublish2": (
        "projects/<project>/submissions/<submission>/unpublish"
    ),
}


def test_every_legacy_route_is_still_in_the_frozen_inventory():
    """Nothing legacy may be dropped without a deliberate rename.

    Resolution itself is covered by ``test_every_frozen_path_resolves`` — the
    subset assertion below is what makes that test cover the legacy surface too.
    """
    assert set(RENAMED_ROUTES) <= LEGACY_ROUTES
    assert set(RENAMED_ROUTES.values()) <= FROZEN_PATHS
    missing = LEGACY_ROUTES - FROZEN_PATHS - set(RENAMED_ROUTES)
    assert not missing, f"legacy paths absent from FROZEN_PATHS: {sorted(missing)}"


@pytest.mark.parametrize(("old", "new"), sorted(RENAMED_ROUTES.items()))
def test_renamed_routes_still_reach_the_same_view(old, new):
    """Temporary: remove with ``legacy_project_urlpatterns`` in the next release."""
    assert resolve(_concrete(old)).func.view_class is resolve(_concrete(new)).func.view_class


def test_every_frozen_path_resolves():
    unresolved = []
    for path in sorted(FROZEN_PATHS | ADDITIVE_PATHS):
        try:
            resolve(_concrete(path))
        except Resolver404 as exc:
            unresolved.append(f"{path}: {exc}")
    assert not unresolved, "documented endpoints no longer resolve:\n" + "\n".join(unresolved)


def test_uuid_converters_reject_non_uuid_ids():
    """The legacy API took free-text ids; a malformed id is now a plain 404."""
    with pytest.raises(Resolver404):
        resolve("/projects/not-a-uuid/submissions")


@pytest.mark.parametrize(
    ("path", "expected_name"),
    [
        ("info/health", "health"),
        ("projects/<project>/submissions", "submission-list"),
        ("projects/<project>/submissions/<submission>/validate", "submission-validate"),
        ("projects/<project>/submissions/<submission>/publish", "submission-publish"),
        ("projects/<project>/submissions/<submission>/unpublish", "submission-unpublish"),
        ("download/isolates", "download-isolates"),
        ("download/query", "download-query"),
        ("search/", "search"),
        ("search/reindex", "reindex"),
        ("admin/stats", "stats"),
        ("admin/jobs", "job-list"),
        ("activity-log/<resource>", "activity-log"),
        ("invites/project/<token>/accept", "project-invite-accept"),
        ("invites/organisation/<token>/accept", "org-invite-accept"),
    ],
)
def test_route_names_are_stable(path, expected_name):
    assert resolve(_concrete(path)).url_name == expected_name


def test_admin_is_mounted_under_its_legacy_prefix():
    """``/admin/`` is the Unfold UI, so ``/admin/stats`` is matched first."""
    assert resolve("/admin/stats").url_name == "stats"
    assert resolve("/admin/jobs").url_name == "job-list"
    assert resolve("/admin/login/").url_name == "admin_login"  # email link, no password
    assert resolve("/admin/sign-in").url_name == "admin_sign_in"
