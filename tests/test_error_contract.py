"""The error surface, frozen.

The React client reads ``response.error`` on every failure and never renders an
HTML page, so *every* non-2xx response has to be JSON with a string ``error``
key — including URLs that match no route, method mismatches and unhandled
exceptions. These tests are the guard rail for that promise; the individual
messages are quoted against the legacy Flask app where the frontend already
depends on them.
"""

from __future__ import annotations

import uuid

import pytest

pytestmark = pytest.mark.django_db


def json_body(response) -> dict:
    assert response["Content-Type"].startswith("application/json"), (
        f"expected JSON, got {response['Content-Type']}: {response.content[:200]!r}"
    )
    body = response.json()
    assert isinstance(body.get("error"), str) and body["error"]
    return body


# ---------------------------------------------------------------------------
# Unauthenticated
# ---------------------------------------------------------------------------
def test_missing_authorisation_header_matches_legacy(api):
    response = api.get("/users/")

    assert response.status_code == 401
    assert json_body(response) == {"error": "No authorization header"}


def test_invalid_token_is_flat_with_token_details(api):
    api.credentials(HTTP_AUTHORIZATION="Bearer not-a-token")
    response = api.get("/users/")
    api.credentials()

    assert response.status_code == 401
    body = json_body(response)
    assert isinstance(body["error"], str)
    assert body["details"]["code"] == "token_not_valid"
    assert body["details"]["messages"][0]["token_class"] == "AgariAccessToken"
    assert body["details"]["messages"][0]["token_type"] == "access"


def test_public_routes_do_not_require_a_header(api):
    response = api.get("/info/health")

    assert response.status_code == 200


# ---------------------------------------------------------------------------
# Not found
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "path",
    [
        "/no/such/route",
        "/projects/not-a-uuid/",
        "/pathogens/nope",
        "/users/../../etc/passwd",
    ],
)
def test_unmatched_paths_answer_json(api, authenticate, system_admin, path):
    authenticate(system_admin)

    response = api.get(path)

    assert response.status_code == 404
    assert json_body(response) == {"error": "Not found"}


def test_missing_resource_answers_json(api, authenticate, system_admin):
    authenticate(system_admin)

    response = api.get(f"/projects/{uuid.uuid4()}/")

    assert response.status_code == 404
    assert json_body(response) == {"error": "Not found"}


def test_user_lookup_misses_use_the_legacy_message(api, authenticate, system_admin):
    authenticate(system_admin)

    response = api.post("/info/userid", {"email": "nobody@example.org"})

    assert response.status_code == 404
    assert json_body(response)["error"] == 'User with email "nobody@example.org" not found'


# ---------------------------------------------------------------------------
# Bad request / method
# ---------------------------------------------------------------------------
def test_empty_body_is_a_flat_400(api, authenticate, system_admin):
    authenticate(system_admin)

    response = api.post("/info/userid", {}, format="json")

    assert response.status_code == 400
    assert json_body(response) == {"error": "No JSON data provided"}


def test_method_not_allowed_is_flat_json(api):
    response = api.patch("/info/health")

    assert response.status_code == 405
    assert json_body(response)["error"] == 'Method "PATCH" not allowed.'


# ---------------------------------------------------------------------------
# Forbidden
# ---------------------------------------------------------------------------
def test_permission_denied_keeps_json_types(api, authenticate, plain_user, project):
    authenticate(plain_user)

    response = api.get(f"/projects/{project.pk}/submissions2")

    assert response.status_code == 403
    body = json_body(response)
    assert body["error"] == "Permission denied"

    details = body["details"]
    # ``access_granted_by`` and the per-role ``checked`` flags are read by the
    # audit UI; routing them through DRF would stringify them to "None"/"True".
    assert details["access_granted_by"] is None
    assert details["attribute_checks"], "expected attribute checks for project roles"
    assert all(check["checked"] is True for check in details["attribute_checks"])
    assert isinstance(details["required_roles"], list)
    assert details["permission_checked"] == "view_project_submissions"
    assert "system_admin_check" in details["checks_performed"]


def test_permission_denied_on_an_admin_route_names_the_permission(api, authenticate, plain_user):
    authenticate(plain_user)

    response = api.get("/users/")

    assert response.status_code == 403
    assert json_body(response)["details"]["permission_checked"] == "system_admin_access"


def test_invisible_project_is_a_404_not_a_403(api, authenticate, plain_user, project):
    """Legacy parity: the detail route hides projects the caller cannot see."""
    authenticate(plain_user)

    response = api.get(f"/projects/{project.pk}")

    assert response.status_code == 404
    assert json_body(response) == {"error": "Project not found or access denied"}


def test_a_trailing_slash_on_a_verbatim_route_is_still_json(
    api, authenticate, system_admin, project
):
    """Flask served detail routes without a trailing slash; keep the JSON 404."""
    authenticate(system_admin)

    response = api.get(f"/projects/{project.pk}/")

    assert response.status_code == 404
    assert json_body(response) == {"error": "Not found"}


# ---------------------------------------------------------------------------
# Server error
# ---------------------------------------------------------------------------
def test_unhandled_exception_answers_json_500(api, monkeypatch):
    from apps.core import views

    def boom(request, *args, **kwargs):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(views.HealthView, "get", boom)
    api.raise_request_exception = False

    response = api.get("/info/health", HTTP_X_REQUEST_ID="trace-me")

    assert response.status_code == 500
    body = json_body(response)
    assert body["error"] == "Internal server error"
    assert body["request_id"] == "trace-me"


def test_server_error_without_a_request_id_omits_it():
    from apps.core.views import server_error

    response = server_error(None)

    assert response.status_code == 500
    assert response.headers["Content-Type"].startswith("application/json")
    assert response.content == b'{"error": "Internal server error"}'
