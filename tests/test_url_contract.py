"""The HTTP surface must match the legacy Flask service.

The React client is unchanged, so this is the test that protects it: every
``@<namespace>.route(...)`` in ``agari-folio/app.py`` has to resolve here. The
test reads the legacy source when it can find it (it lives next to this project
in the monorepo) and always checks the frozen inventory, so a route rename or a
dropped endpoint fails the suite either way.
"""

from __future__ import annotations

import pathlib
import re
import uuid

import pytest
from django.urls import Resolver404, resolve

LEGACY_APP = pathlib.Path(__file__).resolve().parents[2] / "agari-folio" / "app.py"

_NAMESPACE_RE = re.compile(r"^(\w+)_ns = api\.namespace\('([^']+)'")
_ROUTE_RE = re.compile(r"^@(\w+)_ns\.route\('([^']+)'")
_PARAM_RE = re.compile(r"<(?:string|uuid):(\w+)>")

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

#: Canonical name for the few legacy parameter names that are not the model name.
_PARAM_ALIASES = {"resource_id": "resource", "job_id": "job", "project_id": "project"}

#: Endpoints that exist here and had no legacy equivalent. Anything not listed
#: here must be traceable to a legacy route.
ADDITIVE_PATHS = {
    "users/token",  # replaces Keycloak's token endpoint
    "users/password",  # replaces the Keycloak password-change flow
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
    "users/token",
    "users/refresh-token",
    "users/email",
    "users/password",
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
    "projects/<project>/submissions2",
    "projects/<project>/submissions2/<submission>",
    "projects/<project>/submissions/<submission>/isolates",
    "projects/<project>/submissions/<submission>/isolates/<isolate>",
    "projects/<project>/submissions/<submission>/upload2",
    "projects/<project>/submissions/<submission>/files2/<file>",
    "projects/<project>/submissions/<submission>/overwrite",
    "projects/<project>/submissions/<submission>/validate2",
    "projects/<project>/submissions/<submission>/publish2",
    "projects/<project>/submissions/<submission>/unpublish2",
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


def _canonical(name: str) -> str:
    return _PARAM_ALIASES.get(name, name.removesuffix("_id"))


def _normalise(path: str) -> str:
    """``/projects/<uuid:project_id>/`` -> ``projects/<project>/``.

    The trailing slash is significant (``APPEND_SLASH`` is not relied upon), so
    it is preserved.
    """
    path = _PARAM_RE.sub(lambda match: f"<{_canonical(match.group(1))}>", path)
    normalised = path.strip("/")
    return f"{normalised}/" if path.endswith("/") and normalised else normalised


def _concrete(path: str) -> str:
    """Substitute a usable value for every ``<placeholder>`` in ``path``."""
    concrete = "/" + path
    for name, value in SAMPLE_VALUES.items():
        concrete = concrete.replace(f"<{name}>", value)
    assert "<" not in concrete, f"unknown placeholder in {path}"
    return concrete


def _legacy_paths() -> set[str]:
    """``namespace/route`` for every legacy route, normalised for comparison."""
    if not LEGACY_APP.exists():
        pytest.skip(f"legacy checkout not available at {LEGACY_APP}")

    prefixes: dict[str, str] = {}
    paths: set[str] = set()
    for line in LEGACY_APP.read_text().splitlines():
        if match := _NAMESPACE_RE.match(line):
            prefixes[match.group(1)] = match.group(2)
        elif match := _ROUTE_RE.match(line):
            namespace = prefixes.get(match.group(1))
            assert namespace, f"route declared before its namespace: {line}"
            paths.add(_normalise(f"{namespace}{match.group(2)}"))
    assert paths, "no legacy routes found"
    return paths


def test_every_legacy_path_still_resolves():
    unresolved = []
    for path in sorted(_legacy_paths()):
        try:
            resolve(_concrete(path))
        except Resolver404 as exc:
            unresolved.append(f"{path}: {exc}")
    assert not unresolved, "legacy endpoints no longer resolve:\n" + "\n".join(unresolved)


def test_legacy_paths_are_in_the_frozen_inventory():
    missing = _legacy_paths() - FROZEN_PATHS
    assert not missing, f"legacy paths absent from FROZEN_PATHS: {sorted(missing)}"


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
        resolve("/projects/not-a-uuid/submissions2")


@pytest.mark.parametrize(
    ("path", "expected_name"),
    [
        ("info/health", "health"),
        ("projects/<project>/submissions2", "submission-list"),
        ("projects/<project>/submissions/<submission>/validate2", "submission-validate"),
        ("projects/<project>/submissions/<submission>/publish2", "submission-publish"),
        ("projects/<project>/submissions/<submission>/unpublish2", "submission-unpublish"),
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
    assert resolve("/admin/login/").url_name == "login"
