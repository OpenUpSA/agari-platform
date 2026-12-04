"""The non-submission half of the API surface.

Covers the endpoints the React frontend talks to for identity, organisations,
projects, invitations, activity, search and jobs — including the
Keycloak-compatible login routes, which are what make "drop Keycloak" invisible
to the client.
"""

from __future__ import annotations

import html
import json
import re
import uuid
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import pytest
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile

from apps.accounts.models import User
from apps.core.enums import OrgRole, Privacy, ProjectRole
from apps.core.permissions import PERMISSIONS
from apps.core.roles import SYSTEM_ADMIN_GROUP, sync_roles
from apps.invites.models import Invitation, hash_token
from config.version import VERSION
from tests.conftest import PlatformAPIClient, add_project_member

pytestmark = pytest.mark.django_db

LOGIN = "/protocol/openid-connect/token"
PASSWORD = "s3cret-passw0rd"


def _login(api, email, password=None):
    return api.post(
        LOGIN,
        {"grant_type": "password", "username": email, "password": password or PASSWORD},
    )


def _token_from_link(link: str) -> str:
    return parse_qs(urlparse(link).query)["token"][0]


def _mailed_link(to: str) -> str:
    """The newest link mailed to ``to`` — the only place a link may appear.

    API responses never carry links (whoever holds one signs in as the
    recipient), so tests read them out of the locmem outbox like a user would.
    """
    from django.core import mail

    for message in reversed(mail.outbox):
        if to in message.to:
            for url in re.findall(r"https?://[^\s\"'<>]+", message.body):
                url = html.unescape(url)
                if "token=" in url:
                    return url
    raise AssertionError(f"no link was mailed to {to}")


#: Robot sign-in is off by default; the tests that exercise it turn it on and
#: give ``dms`` its own secret, the only way a client_credentials token is issued.
DMS_SECRET = "dms-test-secret"


@pytest.fixture
def client_credentials_on(settings):
    settings.KEYCLOAK_CLIENT_CREDENTIALS_ENABLED = True
    settings.KEYCLOAK_CLIENT_SECRETS = {"dms": DMS_SECRET}


def _client_credentials(api, client_id="dms", secret=DMS_SECRET):
    body = {"grant_type": "client_credentials", "client_id": client_id}
    if secret is not None:
        body["client_secret"] = secret
    return api.post(LOGIN, body)


@pytest.fixture
def submission(api, authenticate, project, project_admin):
    """One draft submission, created through the API."""
    from apps.submissions.models import Submission

    authenticate(project_admin)
    response = api.post(
        f"/projects/{project.pk}/submissions2",
        {"submission_name": "Batch 1", "user_id": str(project_admin.pk)},
    )
    assert response.status_code == 201, response.data
    return Submission.objects.get(pk=response.data["submission"]["id"])


# ---------------------------------------------------------------------------
# health and the permission registry
# ---------------------------------------------------------------------------


def test_health_is_public(api):
    response = api.get("/info/health")

    assert response.status_code == 200
    assert response.json() == {"status": "healthy", "version": VERSION}


def test_database_health_is_public(api):
    response = api.get("/info/health/db")

    assert response.status_code == 200
    assert response.json() == {"status": "healthy"}


def test_the_permission_registry_requires_authentication(api):
    assert api.get("/info/permissions").status_code == 401


def test_the_permission_registry_is_served_verbatim(api, authenticate, plain_user):
    authenticate(plain_user)

    payload = api.get("/info/permissions").json()

    assert set(payload) == set(PERMISSIONS)
    assert payload["create_org"] == list(PERMISSIONS["create_org"])
    assert payload["view_pathogens"] == []


def test_permission_metadata_lists_scopes_and_role_vocabularies(api, authenticate, plain_user):
    authenticate(plain_user)

    payload = api.get("/info/permissions/meta").json()

    assert set(payload) == {"scopes", "scope_values", "org_roles", "project_roles"}
    assert payload["scopes"]["create_org"] == "global"
    assert "organisation" in payload["scope_values"]
    assert payload["org_roles"] == [role.value for role in OrgRole]
    assert payload["project_roles"] == [role.value for role in ProjectRole]


def test_permission_check_grants_a_public_permission_to_anyone(api, authenticate, plain_user):
    authenticate(plain_user)

    payload = api.post(
        "/info/permissions/check", {"permission": "view_projects", "resource_type": "project"}
    ).json()

    assert payload["has_permission"] is True
    assert payload["details"]["access_granted_by"] == "public_permission"


def test_permission_check_denies_a_stranger_on_a_private_project(
    api, authenticate, plain_user, project
):
    authenticate(plain_user)

    payload = api.post(
        "/info/permissions/check",
        {
            "permission": "view_project_submissions",
            "resource_type": "project",
            "resource_id": str(project.pk),
        },
    ).json()

    assert payload["has_permission"] is False
    assert payload["details"]["required_roles"]


def test_permission_check_grants_a_project_admin_through_an_attribute(
    api, authenticate, user_factory, project
):
    user = user_factory("project-admin-check@example.org")
    add_project_member(project, user, ProjectRole.ADMIN)
    authenticate(user)

    payload = api.post(
        "/info/permissions/check",
        {
            "permission": "view_project_submissions",
            "resource_type": "project",
            "resource_id": str(project.pk),
        },
    ).json()

    assert payload["has_permission"] is True
    assert payload["details"]["access_granted_by"].startswith("attribute:")


def test_permission_check_validates_its_body(api, authenticate, plain_user):
    authenticate(plain_user)

    assert api.post("/info/permissions/check", {}).status_code == 400
    assert api.post("/info/permissions/check", {"permission": ""}).status_code == 400


def test_permission_check_ignores_an_unknown_resource(api, authenticate, plain_user):
    authenticate(plain_user)

    payload = api.post(
        "/info/permissions/check",
        {
            "permission": "view_projects",
            "resource_type": "nonsense",
            "resource_id": str(uuid.uuid4()),
        },
    ).json()

    assert payload["has_permission"] is True


# ---------------------------------------------------------------------------
# Keycloak-compatible login
# ---------------------------------------------------------------------------


def test_password_grant_returns_a_keycloak_shaped_token(api, user_factory):
    user = user_factory("login@example.org", password=PASSWORD)

    response = _login(api, user.email)

    assert response.status_code == 200
    payload = response.json()
    for key in (
        "access_token",
        "expires_in",
        "refresh_expires_in",
        "refresh_token",
        "token_type",
        "not-before-policy",
        "session_state",
        "scope",
        "sub",
        "preferred_username",
        "email",
        "email_verified",
        "id_token",
    ):
        assert key in payload, key
    assert payload["token_type"] == "Bearer"
    assert payload["email"] == "login@example.org"
    assert payload["sub"] == str(user.pk)
    # No roles in the token: clients read them from ``/info/whoami``.
    assert "realm_access" not in payload
    assert "resource_access" not in payload


def test_password_grant_accepts_the_client_id_form(api, user_factory):
    user_factory("client@example.org", password=PASSWORD)

    response = api.post(
        LOGIN,
        {
            "grant_type": "password",
            "username": "client@example.org",
            "password": PASSWORD,
            "client_id": "agari-frontend",
        },
    )

    assert response.status_code == 200


def test_password_grant_accepts_the_legacy_email_field(api, user_factory):
    user_factory("email-field@example.org", password=PASSWORD)

    response = api.post(
        LOGIN, {"grant_type": "password", "email": "email-field@example.org", "password": PASSWORD}
    )

    assert response.status_code == 200


def test_password_grant_rejects_bad_credentials(api, user_factory):
    user_factory("login@example.org", password=PASSWORD)

    response = _login(api, "login@example.org", "wrong")

    assert response.status_code == 401
    assert response.json()["error"] == "invalid_grant"
    assert response.json()["error_description"] == "Invalid user credentials"


def test_password_grant_rejects_an_inactive_account(api, user_factory):
    user = user_factory("disabled@example.org", password=PASSWORD, is_active=False)

    response = _login(api, user.email)

    assert response.status_code == 401
    assert response.json()["error_description"] == "Account disabled"


def test_password_grant_requires_a_username_and_password(api):
    response = api.post(LOGIN, {"grant_type": "password"})

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"


def test_an_unsupported_grant_type_is_rejected(api):
    response = api.post(LOGIN, {"grant_type": "urn:ietf:params:oauth:grant-type:device_code"})

    assert response.status_code == 400
    assert response.json()["error"] == "unsupported_grant_type"


# ---------------------------------------------------------------------------
# client credentials: the service account a machine token signs in as
# ---------------------------------------------------------------------------


def test_client_credentials_is_off_by_default(api, roles_synced):
    """No deployed client needs a machine token, so the grant is refused."""
    response = _client_credentials(api)

    assert response.status_code == 400
    assert response.json()["error"] == "unsupported_grant_type"
    assert not User.objects.filter(username="service-account-dms").exists()


@pytest.mark.parametrize("client_id", ["dms", "agari-frontend"])
def test_a_public_client_id_alone_is_not_a_machine_credential(
    api, roles_synced, client_credentials_on, settings, client_id
):
    """The SPA's client ids are public: knowing one must not mint a token."""
    settings.KEYCLOAK_TRUSTED_CLIENT_IDS = ["dms", "agari-frontend"]

    response = _client_credentials(api, client_id=client_id, secret=None)

    assert response.status_code == 401
    assert response.json()["error"] == "invalid_client"


def test_client_credentials_needs_the_clients_own_secret(
    api, roles_synced, client_credentials_on, settings
):
    settings.KEYCLOAK_CLIENT_SECRETS = {"dms": DMS_SECRET, "song": "song-secret"}

    wrong = _client_credentials(api, secret="not-it")
    someone_elses = _client_credentials(api, secret="song-secret")

    assert wrong.status_code == 401
    assert someone_elses.status_code == 401


def test_client_credentials_signs_in_as_the_clients_service_account(
    api, roles_synced, client_credentials_on
):
    response = _client_credentials(api)

    assert response.status_code == 200
    payload = response.json()
    # Without a ``sub`` the token cannot authenticate anything at all.
    assert payload["sub"]
    assert payload["preferred_username"] == "service-account-dms"
    assert payload["email"] == "service-account-dms@service-accounts.invalid"
    assert payload["token_type"] == "Bearer"
    # A machine token is not an interactive session, so there is no ID token.
    assert payload["id_token"] == ""


def test_the_service_account_token_authenticates_as_the_service_account(
    api, roles_synced, client_credentials_on
):
    access_token = _client_credentials(api).json()["access_token"]

    response = api.get("/info/whoami", HTTP_AUTHORIZATION=f"Bearer {access_token}")

    assert response.status_code == 200
    assert response.json()["username"] == "service-account-dms"


def test_the_service_account_holds_the_registry_role(api, roles_synced, client_credentials_on):
    """Its permissions come from the registry, like any other account."""
    from apps.accounts.service_accounts import service_account_username
    from apps.core.enums import Role

    _client_credentials(api)

    user = User.objects.get(username=service_account_username("dms"))
    assert user.is_service_account is True
    assert set(user.groups.values_list("name", flat=True)) == {str(Role.SERVICE_ACCOUNT)}
    # It used to hold create_user, which let it mint a sign-in link for anyone.
    assert not user.has_perm("core.create_user")


def test_the_service_account_cannot_mint_sign_in_links(api, roles_synced, client_credentials_on):
    access_token = _client_credentials(api).json()["access_token"]
    headers = {"HTTP_AUTHORIZATION": f"Bearer {access_token}"}

    created = api.post(
        "/users/",
        {"email": "invited@example.org", "redirect_uri": "https://app.example.org"},
        **headers,
    )
    minted = api.get(
        "/magic-link",
        {"email": "invited@example.org", "redirect_uri": "https://app.example.org"},
        **headers,
    )

    assert created.status_code == 403
    assert minted.status_code == 403


def test_the_service_account_role_can_be_overridden_per_client(
    api, roles_synced, settings, client_credentials_on
):
    """A client may be pointed at any global role, including a custom one."""
    from apps.core.models import RoleDefinition

    role = RoleDefinition.objects.create(key="spa-service", name="SPA service")
    group = Group.objects.create(name="spa-service")
    role.group = group
    role.save(update_fields=["group", "updated_at"])

    settings.KEYCLOAK_SERVICE_ACCOUNT_ROLES = {"dms": ["spa-service"]}

    _client_credentials(api)

    user = User.objects.get(username="service-account-dms")
    assert set(user.groups.values_list("name", flat=True)) == {"spa-service"}


def test_client_credentials_requires_a_client_id(api, client_credentials_on):
    response = api.post(LOGIN, {"grant_type": "client_credentials"})

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_client"


def test_a_client_whose_service_account_is_taken_is_refused(
    api, roles_synced, user_factory, client_credentials_on
):
    """A human holding the derived username must not be signed in as a machine."""
    user_factory("human@example.org", username="service-account-dms")

    response = _client_credentials(api)

    assert response.status_code == 500
    assert response.json()["error"] == "server_error"


def test_service_accounts_are_hidden_from_the_user_directory(
    api, authenticate, system_admin, roles_synced, client_credentials_on
):
    service_account_email = "service-account-dms@service-accounts.invalid"
    _client_credentials(api)
    authenticate(system_admin)

    listing = api.get("/users/").json()
    search = api.get("/users/?search=service-account").json()
    lookup = api.post("/info/userid", {"email": service_account_email})

    assert service_account_email not in {row["email"] for row in listing}
    assert search == []
    assert lookup.status_code == 404


def test_a_machine_account_cannot_be_sent_a_sign_in_link(
    api, authenticate, system_admin, roles_synced, client_credentials_on
):
    from apps.accounts.service_accounts import SERVICE_ACCOUNT_DOMAIN

    _client_credentials(api)  # creates service-account-dms
    authenticate(system_admin)
    body = {"redirect_uri": "https://app.example.org"}

    existing = api.post(
        "/users/", {"email": f"service-account-dms@{SERVICE_ACCOUNT_DOMAIN}", **body}
    )
    reserved = api.post("/users/", {"email": f"robot@{SERVICE_ACCOUNT_DOMAIN}", **body})
    api.force_authenticate(None)
    public = api.post(
        "/users/sign-in-link", {"email": f"service-account-dms@{SERVICE_ACCOUNT_DOMAIN}"}
    )

    assert existing.status_code == 400
    assert reserved.status_code == 400
    assert existing.json()["error"] == "This account cannot sign in"
    assert reserved.json()["error"] == "This address cannot sign in"
    assert public.status_code == 404
    assert not User.objects.filter(email=f"robot@{SERVICE_ACCOUNT_DOMAIN}").exists()


# ---------------------------------------------------------------------------
# authorization code: the code the emailed sign-in link carries
# ---------------------------------------------------------------------------


def _code_from_link(link: str) -> str:
    return parse_qs(urlparse(link).query)["code"][0]


def _magic_link(api, authenticate, system_admin, email="spa@example.org") -> str:
    """``POST /users/`` as an administrator, returning the emailed link."""
    authenticate(system_admin)
    response = api.post("/users/", {"email": email, "redirect_uri": "https://app.example.org"})
    assert response.status_code == 200, response.data
    assert "link" not in response.json()
    return _mailed_link(email)


def _exchange(api, code: str, **extra):
    return api.post(
        LOGIN,
        {"grant_type": "authorization_code", "client_id": "dms", "code": code, **extra},
    )


def test_the_link_code_signs_the_react_callback_in(api, authenticate, system_admin):
    """The unchanged SPA posts ``?code=`` to the token endpoint."""
    link = _magic_link(api, authenticate, system_admin)

    response = _exchange(api, _code_from_link(link), redirect_uri="https://app.example.org")

    assert response.status_code == 200
    payload = response.json()
    assert payload["email"] == "spa@example.org"
    assert payload["sub"] == str(User.objects.get(email="spa@example.org").pk)
    assert payload["token_type"] == "Bearer"
    # The token signs the account in — this is what the SPA then uses.
    browser = PlatformAPIClient()
    whoami = browser.get("/info/whoami", HTTP_AUTHORIZATION=f"Bearer {payload['access_token']}")
    assert whoami.status_code == 200
    assert whoami.json()["email"] == "spa@example.org"


def test_the_link_code_is_single_use(api, authenticate, system_admin):
    code = _code_from_link(_magic_link(api, authenticate, system_admin))

    assert _exchange(api, code).status_code == 200
    replayed = _exchange(api, code)

    assert replayed.status_code == 400
    assert replayed.json()["error"] == "invalid_grant"


def test_exchanging_the_code_consumes_the_accept_endpoint_too(api, authenticate, system_admin):
    link = _magic_link(api, authenticate, system_admin)
    token = _token_from_link(link)

    _exchange(api, _code_from_link(link))

    assert api.post(f"/invites/login/{token}/accept").status_code >= 400


def test_an_unknown_code_is_refused(api):
    response = _exchange(api, "not-a-real-code")

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"


def test_the_code_grant_requires_a_code(api):
    response = api.post(LOGIN, {"grant_type": "authorization_code", "client_id": "dms"})

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_request"


def test_the_service_account_role_default_matches_the_registry(settings):
    from apps.core.enums import Role

    assert settings.KEYCLOAK_SERVICE_ACCOUNT_ROLE == str(Role.SERVICE_ACCOUNT)


def test_refresh_grant_returns_a_new_access_token(api, user_factory):
    user = user_factory("refresh@example.org", password=PASSWORD)
    tokens = _login(api, user.email).json()

    response = api.post(
        LOGIN,
        {
            "grant_type": "refresh_token",
            "refresh_token": tokens["refresh_token"],
            "client_id": "agari-frontend",
        },
    )

    assert response.status_code == 200
    assert response.json()["access_token"]


def test_refresh_grant_rejects_a_bogus_token(api):
    response = api.post(LOGIN, {"grant_type": "refresh_token", "refresh_token": "nope"})

    assert response.status_code == 401


def test_a_token_from_the_login_endpoint_authenticates_api_calls(api, user_factory):
    user = user_factory("bearer@example.org", password=PASSWORD)
    access_token = _login(api, user.email).json()["access_token"]

    response = api.get("/info/whoami", HTTP_AUTHORIZATION=f"Bearer {access_token}")

    assert response.status_code == 200
    assert response.json()["email"] == "bearer@example.org"


def test_legacy_users_token_route_still_works(api, user_factory):
    user = user_factory("legacy@example.org", password=PASSWORD)

    response = api.post("/users/token", {"email": user.email, "password": PASSWORD})

    assert response.status_code == 200
    assert response.json()["access_token"]


def test_legacy_refresh_token_route_still_works(api, user_factory):
    user = user_factory("legacy-refresh@example.org", password=PASSWORD)
    tokens = api.post("/users/token", {"email": user.email, "password": PASSWORD}).json()

    response = api.post("/users/refresh-token", {"refresh_token": tokens["refresh_token"]})

    assert response.status_code == 200
    assert response.json()["access_token"]


def test_users_token_accepts_the_keycloak_username_field(api, user_factory):
    user = user_factory("username-alias@example.org", password=PASSWORD)

    response = api.post("/users/token", {"username": user.email, "password": PASSWORD})

    assert response.status_code == 200
    assert response.json()["preferred_username"] == user.email


def test_users_token_requires_an_identifier(api, user_factory):
    user_factory("no-identifier@example.org", password=PASSWORD)

    response = api.post("/users/token", {"password": PASSWORD})

    assert response.status_code == 401
    assert "email" in response.json()["errors"]


def test_login_is_case_insensitive_on_both_routes(api, user_factory):
    user = user_factory("mixed-case@example.org", password=PASSWORD)

    assert _login(api, user.email.upper()).status_code == 200
    assert (
        api.post(
            "/users/token", {"email": "Mixed-Case@Example.ORG", "password": PASSWORD}
        ).status_code
        == 200
    )


def test_the_oidc_discovery_document_is_served(api, settings):
    response = api.get("/.well-known/openid-configuration")

    assert response.status_code == 200
    payload = response.json()
    assert payload["issuer"] == settings.SITE_URL
    assert payload["token_endpoint"] == f"{settings.SITE_URL}/protocol/openid-connect/token"
    # No realm to advertise: AGARI is single-tenant.
    assert "realm" not in payload


def test_userinfo_returns_the_claims_for_a_valid_token(api, user_factory):
    user = user_factory("userinfo@example.org", password=PASSWORD)
    access_token = _login(api, user.email).json()["access_token"]

    payload = api.get(
        "/protocol/openid-connect/userinfo",
        HTTP_AUTHORIZATION=f"Bearer {access_token}",
    ).json()

    assert payload["email"] == "userinfo@example.org"
    assert payload["sub"] == str(user.pk)
    assert "realm_access" not in payload


def test_introspection_reports_an_active_token(api, user_factory):
    user = user_factory("introspect@example.org", password=PASSWORD)
    access_token = _login(api, user.email).json()["access_token"]

    payload = api.post("/protocol/openid-connect/token/introspect", {"token": access_token}).json()

    assert payload["active"] is True
    assert payload["email"] == "introspect@example.org"


def test_the_catch_all_oidc_route_returns_a_json_404(api):
    response = api.get("/protocol/openid-connect/nope")

    assert response.status_code == 404
    assert response.json()["error"] == "not_found"


# ---------------------------------------------------------------------------
# whoami and user id lookup
# ---------------------------------------------------------------------------


def test_whoami_requires_authentication(api):
    response = api.get("/info/whoami")

    assert response.status_code == 401


def test_whoami_payload_shape(api, authenticate, plain_user):
    authenticate(plain_user)

    payload = api.get("/info/whoami").json()

    assert payload["is_authenticated"] is True
    assert payload["user_id"] == str(plain_user.pk)
    assert payload["email"] == plain_user.email
    assert payload["roles"] == []
    assert payload["attributes"] == {
        "project-admin": [],
        "project-contributor": [],
        "project-viewer": [],
    }


def test_whoami_roles_and_attributes_reflect_memberships(
    api, authenticate, user_factory, organisation, project
):
    from apps.organisations.models import OrganisationMembership

    user = user_factory("member@example.org")
    OrganisationMembership.objects.create(
        organisation=organisation, user=user, role=OrgRole.CONTRIBUTOR
    )
    add_project_member(project, user, ProjectRole.VIEWER)
    authenticate(user)

    payload = api.get("/info/whoami").json()

    assert payload["roles"] == ["agari-org-contributor", "attr-project-viewer"]
    assert payload["attributes"]["project-viewer"] == [str(project.pk)]
    assert payload["organisation_id"] == [str(organisation.pk)]


def test_userid_lookup_is_public(api, plain_user):
    payload = api.post("/info/userid", {"email": plain_user.email}).json()

    assert payload == {"user_id": str(plain_user.pk)}


def test_userid_lookup_validates_and_misses(api, plain_user):
    assert api.post("/info/userid", {}).status_code == 400
    assert api.post("/info/userid", {"email": ""}).status_code == 400
    assert api.post("/info/userid", {"email": "nobody@example.org"}).status_code == 404


def test_userid_lookup_hides_a_disabled_account(api, user_factory):
    user = user_factory("gone@example.org", is_active=False)

    assert api.post("/info/userid", {"email": user.email}).status_code == 404


# ---------------------------------------------------------------------------
# /users/ administration
# ---------------------------------------------------------------------------


def test_listing_users_requires_a_system_admin(api, authenticate, plain_user):
    authenticate(plain_user)

    assert api.get("/users/").status_code == 403


def test_a_system_admin_can_list_users(api, authenticate, user_factory, system_admin):
    user_factory("someone-else@example.org")
    authenticate(system_admin)

    payload = api.get("/users/").json()

    emails = {item["email"] for item in payload}
    assert "someone-else@example.org" in emails


def test_listing_users_can_be_searched(api, authenticate, user_factory, system_admin):
    user_factory("needle@example.org")
    user_factory("haystack@example.org")
    authenticate(system_admin)

    payload = api.get("/users/?search=needle").json()

    assert [item["email"] for item in payload] == ["needle@example.org"]


def test_creating_a_user_issues_a_magic_link(api, authenticate, system_admin, mailoutbox):
    from apps.accounts.models import User

    authenticate(system_admin)

    response = api.post(
        "/users/",
        {"email": "brand-new@example.org", "redirect_uri": "https://app.example.org"},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["message"] == "Magic link sent successfully"
    assert payload["email"] == "brand-new@example.org"
    assert "link" not in payload  # only the mailbox owner may hold the link
    assert len(mailoutbox) == 1
    message = mailoutbox[0]
    assert message.subject == "Your AGARI sign-in link"
    assert message.to == ["brand-new@example.org"]
    assert "token=" in message.body  # the emailed link itself, not just the API response
    assert message.alternatives and message.alternatives[0][1] == "text/html"
    user = User.objects.get(email="brand-new@example.org")
    assert user.has_usable_password() is False
    assert user.is_active is True


def test_creating_a_user_requires_a_redirect_uri(api, authenticate, system_admin):
    authenticate(system_admin)

    response = api.post("/users/", {"email": "no-redirect@example.org"})

    assert response.status_code == 400


def test_requesting_a_link_for_an_existing_email_reissues_without_duplicating(
    api, authenticate, system_admin, user_factory
):
    from apps.accounts.models import User

    user_factory("existing@example.org")
    authenticate(system_admin)

    response = api.post(
        "/users/", {"email": "existing@example.org", "redirect_uri": "https://app.example.org"}
    )

    assert response.status_code == 200
    assert User.objects.filter(email="existing@example.org").count() == 1


def test_creating_a_user_requires_the_create_user_permission(api, authenticate, plain_user):
    authenticate(plain_user)

    response = api.post("/users/", {"email": "nope@example.org", "redirect_uri": "https://x.org"})

    assert response.status_code == 403


def test_a_user_can_edit_their_own_profile(api, authenticate, plain_user):
    authenticate(plain_user)

    response = api.put(f"/users/{plain_user.pk}", {"name": "Renamed", "title": "Dr"})

    assert response.status_code == 200
    payload = response.json()
    assert payload["message"] == "User updated successfully"
    assert payload["is_self_edit"] is True
    plain_user.refresh_from_db()
    assert plain_user.name == "Renamed"


def test_a_user_cannot_promote_themselves(api, authenticate, plain_user):
    authenticate(plain_user)

    response = api.put(f"/users/{plain_user.pk}", {"is_system_admin": True, "is_staff": True})

    assert response.status_code == 400
    assert "not allowed for self-editing" in response.json()["errors"]["error"][0]
    plain_user.refresh_from_db()
    assert plain_user.is_staff is False
    assert plain_user.is_superuser is False


def test_a_self_edit_with_no_usable_field_is_rejected(api, authenticate, plain_user):
    authenticate(plain_user)

    response = api.put(f"/users/{plain_user.pk}", {})

    assert response.status_code == 400


def test_a_plain_user_cannot_edit_somebody_else(api, authenticate, plain_user, user_factory):
    victim = user_factory("victim@example.org")
    authenticate(plain_user)

    assert api.put(f"/users/{victim.pk}", {"name": "Hacked"}).status_code == 403
    victim.refresh_from_db()
    assert victim.name != "Hacked"


def test_a_plain_user_cannot_read_somebody_else(api, authenticate, plain_user, user_factory):
    victim = user_factory("readable@example.org")
    authenticate(plain_user)

    assert api.get(f"/users/{victim.pk}").status_code == 403


def test_a_user_can_read_their_own_record(api, authenticate, plain_user):
    authenticate(plain_user)

    payload = api.get(f"/users/{plain_user.pk}").json()

    assert payload["id"] == str(plain_user.pk)
    assert payload["is_system_admin"] is False


def test_an_admin_can_edit_a_user_in_their_organisation(
    api, authenticate, org_owner, organisation, user_factory
):
    from apps.organisations.models import OrganisationMembership

    member = user_factory("colleague@example.org", password=PASSWORD)
    OrganisationMembership.objects.create(
        organisation=organisation, user=member, role=OrgRole.VIEWER
    )
    authenticate(org_owner)

    response = api.put(f"/users/{member.pk}", {"title": "Research fellow"})

    assert response.status_code == 200
    member.refresh_from_db()
    assert member.title == "Research fellow"


def test_disabling_a_user_emails_them(api, authenticate, system_admin, user_factory, mailoutbox):
    """Legacy ``toggle_access``: the account owner is told about the change."""
    victim = user_factory("disabled@example.org")
    authenticate(system_admin)

    response = api.delete(f"/users/{victim.pk}")

    assert response.status_code == 200
    assert response.json() == {"message": "User disabled successfully"}
    victim.refresh_from_db()
    assert victim.is_active is False
    assert len(mailoutbox) == 1
    assert mailoutbox[0].subject == "Regarding your AGARI account"
    assert mailoutbox[0].to == [victim.email]
    assert "disabled" in mailoutbox[0].body


def test_enabling_a_user_emails_them(api, authenticate, system_admin, user_factory, mailoutbox):
    victim = user_factory("re-enabled@example.org", is_active=False)
    authenticate(system_admin)

    response = api.post(f"/users/{victim.pk}")

    assert response.status_code == 200
    assert response.json() == {"message": "User enabled successfully"}
    victim.refresh_from_db()
    assert victim.is_active is True
    assert len(mailoutbox) == 1
    assert "enabled" in mailoutbox[0].body


def test_a_failed_notification_does_not_fail_the_toggle(
    api, authenticate, system_admin, user_factory
):
    """Best effort: the flag is already flipped, so mail trouble must not 500."""
    victim = user_factory("unreachable@example.org")
    authenticate(system_admin)

    with patch("apps.invites.services.send_template_mail", return_value=False):
        response = api.delete(f"/users/{victim.pk}")

    assert response.status_code == 200
    victim.refresh_from_db()
    assert victim.is_active is False


def test_a_plain_user_cannot_enable_or_disable_anybody(api, authenticate, plain_user, user_factory):
    victim = user_factory("protected@example.org")
    authenticate(plain_user)

    assert api.delete(f"/users/{victim.pk}").status_code == 403
    assert api.post(f"/users/{victim.pk}").status_code == 403


def test_a_user_can_change_their_own_password(api, authenticate, user_factory):
    user = user_factory("password-change@example.org", password=PASSWORD)
    authenticate(user)

    response = api.post(
        "/users/password", {"current_password": PASSWORD, "new_password": "brand-new-passw0rd"}
    )

    assert response.status_code == 200
    assert response.json()["message"] == "Password updated successfully"
    user.refresh_from_db()
    assert user.check_password("brand-new-passw0rd")


def test_changing_a_password_with_a_bad_current_password_fails(api, authenticate, user_factory):
    user = user_factory("bad-current@example.org", password=PASSWORD)
    authenticate(user)

    response = api.post(
        "/users/password", {"current_password": "wrong", "new_password": "brand-new-passw0rd"}
    )

    assert response.status_code == 400
    user.refresh_from_db()
    assert user.check_password(PASSWORD)


def test_a_password_change_requires_a_long_enough_new_password(api, authenticate, user_factory):
    user = user_factory("short-password@example.org", password=PASSWORD)
    authenticate(user)

    response = api.post("/users/password", {"current_password": PASSWORD, "new_password": "short"})

    assert response.status_code == 400


def test_a_user_cannot_disable_their_own_account(api, authenticate, system_admin):
    authenticate(system_admin)

    response = api.delete(f"/users/{system_admin.pk}")

    assert response.status_code == 400
    assert response.json()["error"] == "You cannot disable your own account."


def test_disabling_a_user_needs_manage_users(api, authenticate, plain_user, user_factory):
    victim = user_factory("protected@example.org")
    authenticate(plain_user)

    assert api.delete(f"/users/{victim.pk}").status_code == 403
    victim.refresh_from_db()
    assert victim.is_active is True


def test_a_system_admin_can_disable_then_enable_a_user(
    api, authenticate, system_admin, user_factory
):
    victim = user_factory("togglable@example.org")
    authenticate(system_admin)

    assert api.delete(f"/users/{victim.pk}").json() == {"message": "User disabled successfully"}
    victim.refresh_from_db()
    assert victim.is_active is False

    assert api.post(f"/users/{victim.pk}").json() == {"message": "User enabled successfully"}
    victim.refresh_from_db()
    assert victim.is_active is True


def test_hard_deleting_a_user_requires_manage_users(api, authenticate, plain_user, user_factory):
    victim = user_factory("protected@example.org")
    authenticate(plain_user)

    assert api.delete(f"/users/{victim.pk}/hard-delete").status_code == 403


def test_a_system_admin_can_hard_delete_a_user(api, authenticate, system_admin, user_factory):
    victim = user_factory("doomed@example.org")
    authenticate(system_admin)

    payload = api.delete(f"/users/{victim.pk}/hard-delete").json()

    assert payload["message"] == "User deleted successfully"
    assert payload["user_id"] == str(victim.pk)


def test_a_system_admin_cannot_hard_delete_themselves(api, authenticate, system_admin):
    authenticate(system_admin)

    response = api.delete(f"/users/{system_admin.pk}/hard-delete")

    assert response.status_code == 400
    assert response.json()["error"] == "You cannot delete your own account."


def test_the_roles_endpoint_reflects_current_memberships(
    api, authenticate, user_factory, system_admin, organisation, project
):
    from apps.organisations.models import OrganisationMembership

    user = user_factory("roled@example.org")
    OrganisationMembership.objects.create(organisation=organisation, user=user, role=OrgRole.ADMIN)
    add_project_member(project, user, ProjectRole.VIEWER)
    authenticate(system_admin)

    payload = api.get(f"/users/{user.pk}/roles").json()

    assert payload["roles"] == ["agari-org-admin", "attr-project-viewer"]
    assert {membership["scope"] for membership in payload["memberships"]} == {
        "organisation",
        "project",
    }
    assert {membership["role_identifier"] for membership in payload["memberships"]} == {
        "agari-org-admin",
        "attr-project-viewer",
    }


def test_the_roles_endpoint_requires_view_users(api, authenticate, plain_user, user_factory):
    victim = user_factory("not-viewable@example.org")
    authenticate(plain_user)

    assert api.get(f"/users/{victim.pk}/roles").status_code == 403


def test_email_change_issues_a_confirmation_link(api, authenticate, plain_user, mailoutbox):
    authenticate(plain_user)

    response = api.put(
        "/users/email",
        {"new_email": "moved@example.org", "redirect_uri": "https://app.example.org"},
    )

    assert response.status_code == 200
    assert response.json()["message"] == "Confirmation email sent successfully"
    assert len(mailoutbox) == 1
    message = mailoutbox[0]
    assert message.subject == "Confirm your new email for AGARI"
    assert message.to == ["plain@example.org"]
    assert "moved@example.org" in message.body
    assert "confirm-email-change" in message.body
    plain_user.refresh_from_db()
    assert plain_user.email == "plain@example.org"


def test_email_change_requires_the_new_address(api, authenticate, plain_user):
    authenticate(plain_user)

    response = api.put("/users/email", {"redirect_uri": "https://app.example.org"})

    assert response.status_code == 400
    assert response.json()["error"] == "new_email is required for confirmation link"


def test_email_change_rejects_an_empty_body(api, authenticate, plain_user):
    authenticate(plain_user)

    response = api.put("/users/email", {})

    assert response.status_code == 400
    assert response.json()["error"] == "No JSON data provided"


def test_email_change_rejects_an_address_that_is_taken(api, authenticate, plain_user, user_factory):
    user_factory("taken@example.org")
    authenticate(plain_user)

    response = api.put("/users/email", {"new_email": "taken@example.org"})

    assert response.status_code == 400


# ---------------------------------------------------------------------------
# organisations
# ---------------------------------------------------------------------------


def test_creating_an_organisation_follows_the_registry(api, authenticate, plain_user, roles_synced):
    """``create_org`` is a system-admin permission, as it was in the legacy app."""
    authenticate(plain_user)

    assert api.post("/organisations/", {"name": "Not Allowed"}).status_code == 403


def test_an_organisation_is_created_with_the_caller_as_owner(
    api, authenticate, system_admin, roles_synced
):
    from apps.organisations.models import OrganisationMembership

    authenticate(system_admin)

    response = api.post("/organisations/", {"name": "New Institute"})

    assert response.status_code == 201
    payload = response.json()
    assert payload["message"] == "Organisation created successfully"
    organisation_id = payload["organisation"]["id"]
    assert OrganisationMembership.objects.filter(
        organisation_id=organisation_id, user=system_admin, role=OrgRole.OWNER
    ).exists()


def test_creating_an_organisation_without_a_name_is_rejected(
    api, authenticate, system_admin, roles_synced
):
    authenticate(system_admin)

    assert api.post("/organisations/", {}).status_code == 400
    assert api.post("/organisations/", {"description": "no name"}).status_code == 400


def test_a_duplicate_organisation_name_is_a_conflict(
    api, authenticate, system_admin, roles_synced, organisation
):
    authenticate(system_admin)

    response = api.post("/organisations/", {"name": organisation.name})

    assert response.status_code == 409
    assert "already exists" in response.json()["error"]


def test_listing_organisations_shows_only_what_the_caller_belongs_to(
    api, authenticate, org_owner, organisation, plain_user
):
    authenticate(plain_user)

    assert api.get("/organisations/").json() == []

    authenticate(org_owner)
    payload = api.get("/organisations/").json()
    assert [item["id"] for item in payload] == [str(organisation.pk)]


def test_a_system_admin_sees_every_organisation(api, authenticate, system_admin, organisation):
    authenticate(system_admin)

    assert [item["id"] for item in api.get("/organisations/").json()] == [str(organisation.pk)]


def test_an_organisation_lists_its_own_members(
    api, authenticate, org_owner, organisation, user_factory
):
    from apps.organisations.models import OrganisationMembership

    other = user_factory("stranger@example.org")
    authenticate(org_owner)

    members = api.get(f"/organisations/{organisation.pk}/members").json()

    assert [member["user_id"] for member in members] == [str(org_owner.pk)]

    api.post(
        f"/organisations/{organisation.pk}/members",
        {"user_id": str(other.pk), "role": OrgRole.VIEWER.value, "force_role": True},
    )
    members = api.get(f"/organisations/{organisation.pk}/members").json()
    assert {member["user_id"] for member in members} == {str(org_owner.pk), str(other.pk)}
    assert OrganisationMembership.objects.filter(user=other, role=OrgRole.VIEWER).exists()


def test_adding_an_org_member_without_force_role_sends_an_invite(
    api, authenticate, org_owner, organisation, user_factory, mailoutbox
):
    invitee = user_factory("invitee@example.org")
    authenticate(org_owner)

    response = api.post(
        f"/organisations/{organisation.pk}/members",
        {
            "user_id": str(invitee.pk),
            "role": OrgRole.VIEWER.value,
            "redirect_uri": "https://app.example.org",
        },
    )

    assert response.status_code == 200
    assert response.json()["message"] == "Invitation email sent successfully"
    assert Invitation.objects.filter(user=invitee, invitation_type="organisation").count() == 1
    (message,) = mailoutbox
    assert message.to == ["invitee@example.org"]
    assert message.subject == "You've been invited to AGARI"
    assert "/accept-invite-org" in message.body
    assert message.alternatives


def test_an_outsider_cannot_list_org_members(api, authenticate, organisation, user_factory):
    outsider = user_factory("outsider@example.org")
    authenticate(outsider)

    assert api.get(f"/organisations/{organisation.pk}/members").status_code == 403


def test_an_org_owner_can_transfer_ownership(
    api, authenticate, org_owner, organisation, user_factory
):
    successor = user_factory("successor@example.org")
    authenticate(org_owner)

    response = api.post(
        f"/organisations/{organisation.pk}/owner",
        {
            "current_owner_id": str(org_owner.pk),
            "new_owner_id": str(successor.pk),
            "redirect_uri": "https://app.example.org",
        },
    )

    assert response.status_code == 200
    assert Invitation.objects.filter(user=successor, role=OrgRole.OWNER.value).count() == 1


def test_transferring_to_the_current_owner_is_a_no_op_error(
    api, authenticate, org_owner, organisation
):
    authenticate(org_owner)

    response = api.post(
        f"/organisations/{organisation.pk}/owner",
        {"current_owner_id": str(org_owner.pk), "new_owner_id": str(org_owner.pk)},
    )

    assert response.status_code == 400
    assert response.json()["error"] == "The new owner must be a different user."


def test_transferring_ownership_needs_both_user_ids(
    api, authenticate, org_owner, organisation, user_factory
):
    successor = user_factory("successor@example.org")
    authenticate(org_owner)

    response = api.post(
        f"/organisations/{organisation.pk}/owner", {"new_owner_id": str(successor.pk)}
    )

    assert response.status_code == 400
    assert response.json()["error"] == "This field is required."


def test_an_org_owner_can_rename_the_organisation(api, authenticate, org_owner, organisation):
    authenticate(org_owner)

    response = api.put(f"/organisations/{organisation.pk}", {"name": "Renamed Institute"})

    assert response.status_code == 200
    assert response.json()["message"] == "Organisation updated successfully"
    organisation.refresh_from_db()
    assert organisation.name == "Renamed Institute"


def test_renaming_requires_manage_org_settings(api, authenticate, organisation, plain_user):
    authenticate(plain_user)

    assert api.put(f"/organisations/{organisation.pk}", {"name": "Nope"}).status_code == 403


def test_deleting_an_organisation_with_projects_is_refused(
    api, authenticate, system_admin, organisation, project
):
    authenticate(system_admin)

    response = api.delete(f"/organisations/{organisation.pk}")

    assert response.status_code == 400
    assert "still belong to it" in response.json()["error"]


def test_deleting_an_organisation_needs_delete_org(api, authenticate, org_owner, organisation):
    authenticate(org_owner)

    assert api.delete(f"/organisations/{organisation.pk}").status_code == 403


def test_an_org_owner_can_delete_an_empty_organisation(
    api, authenticate, system_admin, roles_synced
):
    authenticate(system_admin)
    created = api.post("/organisations/", {"name": "Ephemeral"}).json()["organisation"]["id"]

    response = api.delete(f"/organisations/{created}")

    assert response.status_code == 200
    assert "deleted successfully" in response.json()["message"]


def test_a_membership_can_be_removed(api, authenticate, org_owner, organisation, user_factory):
    from apps.organisations.models import OrganisationMembership

    member = user_factory("removable@example.org")
    OrganisationMembership.objects.create(
        organisation=organisation, user=member, role=OrgRole.VIEWER
    )
    authenticate(org_owner)

    response = api.delete("/organisations/members", {"user_id": str(member.pk)})

    assert response.status_code == 200
    assert response.json() == f"Removed role {OrgRole.VIEWER.value}"
    assert OrganisationMembership.objects.filter(user=member, deleted_at__isnull=True).count() == 0


def test_removing_an_unknown_member_is_404(api, authenticate, org_owner):
    authenticate(org_owner)

    response = api.delete("/organisations/members", {"user_id": str(uuid.uuid4())})

    assert response.status_code == 404


# ---------------------------------------------------------------------------
# projects
# ---------------------------------------------------------------------------


def test_listing_projects_is_public_and_paginated(api, authenticate, org_owner, project):
    authenticate(org_owner)

    payload = api.get("/projects/").json()

    assert payload["pagination"]["total_count"] >= 1
    assert payload["filters"] == {"organisation_id": None, "pathogen_id": None, "search": None}
    assert any(item["id"] == str(project.pk) for item in payload["projects"])


def test_a_private_project_is_hidden_from_anonymous_callers(api, project):
    payload = api.get("/projects/").json()

    assert all(item["id"] != str(project.pk) for item in payload["projects"])


def test_project_listing_validates_its_pagination(api):
    assert api.get("/projects/?page=0").status_code == 400
    assert api.get("/projects/?limit=abc").status_code == 400
    assert api.get("/projects/?pathogen_id=not-a-uuid").status_code == 400


def test_project_listing_can_be_filtered_by_pathogen(api, authenticate, org_owner, project):
    authenticate(org_owner)

    payload = api.get(f"/projects/?pathogen_id={project.pathogen_id}").json()

    assert [item["id"] for item in payload["projects"]] == [str(project.pk)]


def test_project_listing_can_be_searched(api, authenticate, org_owner, project):
    authenticate(org_owner)

    payload = api.get(f"/projects/?search={project.name[:4]}").json()

    assert payload["filters"]["search"] == project.name[:4]
    assert payload["pagination"]["total_count"] >= 1


def test_creating_a_project_requires_a_pathogen(api, authenticate, org_owner):
    authenticate(org_owner)

    assert api.post("/projects/", {}).status_code == 400
    response = api.post("/projects/", {"name": "No pathogen"})
    assert response.status_code == 400
    assert response.json()["error"] == "Associated pathogen_id is required"


def test_creating_a_project_with_an_unknown_pathogen_is_rejected(api, authenticate, org_owner):
    authenticate(org_owner)

    response = api.post("/projects/", {"name": "Bad pathogen", "pathogen_id": str(uuid.uuid4())})

    assert response.status_code == 400
    assert "not found" in response.json()["error"]


def test_creating_a_project_makes_the_creator_a_project_admin(
    api, authenticate, org_owner, pathogen
):
    from apps.projects.models import ProjectMembership

    authenticate(org_owner)

    response = api.post("/projects/", {"name": "Created Project", "pathogen_id": str(pathogen.pk)})

    assert response.status_code == 201
    project_id = response.json()["project"]["id"]
    assert ProjectMembership.objects.filter(
        project_id=project_id, user=org_owner, role=ProjectRole.ADMIN
    ).exists()


def test_a_user_without_an_organisation_cannot_create_a_project(
    api, authenticate, plain_user, pathogen
):
    authenticate(plain_user)

    response = api.post("/projects/", {"name": "Homeless", "pathogen_id": str(pathogen.pk)})

    assert response.status_code == 403


def test_project_detail_is_readable_by_anyone(api, organisation, pathogen, user_factory):
    from apps.core.enums import Privacy
    from apps.projects.models import Project

    public_project = Project.objects.create(
        name="Open project",
        organisation=organisation,
        pathogen=pathogen,
        privacy=Privacy.PUBLIC,
        user=user_factory("public-creator@example.org"),
    )

    response = api.get(f"/projects/{public_project.pk}")

    assert response.status_code == 200
    assert response.json()["id"] == str(public_project.pk)


def test_a_private_project_detail_is_404_for_an_anonymous_caller(api, project):
    assert api.get(f"/projects/{project.pk}").status_code == 404


def test_project_detail_is_404_for_an_unknown_id(api):
    assert api.get(f"/projects/{uuid.uuid4()}").status_code == 404


def test_editing_a_project_requires_a_role(api, authenticate, plain_user, project):
    authenticate(plain_user)

    assert api.put(f"/projects/{project.pk}", {"name": "Nope"}).status_code == 403


def test_a_project_admin_cannot_edit_a_project(api, authenticate, project_admin, project):
    """``edit_projects`` is an organisation-level permission, as in the legacy registry."""
    authenticate(project_admin)

    assert api.put(f"/projects/{project.pk}", {"description": "Nope"}).status_code == 403


def test_an_org_owner_can_edit_a_project(api, authenticate, org_owner, project):
    authenticate(org_owner)

    response = api.put(f"/projects/{project.pk}", {"description": "Updated description"})

    assert response.status_code == 200
    project.refresh_from_db()
    assert project.description == "Updated description"


def test_deleting_a_project_soft_deletes_it(api, authenticate, org_owner, project):
    authenticate(org_owner)

    response = api.delete(f"/projects/{project.pk}")

    assert response.status_code == 200
    assert response.json()["delete_type"] == "soft"
    project.refresh_from_db()
    assert project.deleted_at is not None


def test_restoring_a_project_requires_a_system_admin(api, authenticate, org_owner, project):
    authenticate(org_owner)
    api.delete(f"/projects/{project.pk}")

    assert api.post(f"/projects/{project.pk}/restore").status_code == 403


def test_a_system_admin_can_restore_a_project(api, authenticate, system_admin, project):
    authenticate(system_admin)
    api.delete(f"/projects/{project.pk}")

    response = api.post(f"/projects/{project.pk}/restore")

    assert response.status_code == 200
    project.refresh_from_db()
    assert project.deleted_at is None


def test_restoring_a_live_project_is_404(api, authenticate, system_admin, project):
    authenticate(system_admin)

    assert api.post(f"/projects/{project.pk}/restore").status_code == 404


def test_project_users_are_grouped_by_role(api, authenticate, project_admin, project):
    authenticate(project_admin)

    payload = api.get(f"/projects/{project.pk}/users").json()

    assert payload["project_id"] == str(project.pk)
    assert [user["user_id"] for user in payload["project_admins"]] == [str(project_admin.pk)]
    assert payload["total_users"] == 1


def test_directly_adding_a_project_user_needs_a_valid_role_and_user(
    api, authenticate, project_admin, project, user_factory
):
    other = user_factory("added@example.org")
    authenticate(project_admin)

    base = f"/projects/{project.pk}/users"
    assert api.post(base, {"user_id": str(other.pk), "role": "nonsense"}).status_code == 400
    assert api.post(base, {"user_id": str(other.pk), "role": "project-viewer"}).status_code == 400
    assert (
        api.post(
            base,
            {
                "user_id": str(uuid.uuid4()),
                "role": "project-viewer",
                "redirect_uri": "https://app.example.org",
            },
        ).status_code
        == 404
    )


def test_directly_adding_a_project_user_creates_the_membership(
    api, authenticate, project_admin, project, user_factory
):
    from apps.projects.models import ProjectMembership

    other = user_factory("directly-added@example.org")
    authenticate(project_admin)

    response = api.post(
        f"/projects/{project.pk}/users",
        {
            "user_id": str(other.pk),
            "role": ProjectRole.VIEWER.value,
            "redirect_uri": "https://app.example.org",
            "force_role": True,
        },
    )

    assert response.status_code == 200
    assert response.json() == f"User role updated for project {project.pk}"
    assert ProjectMembership.objects.filter(
        user=other, project=project, role=ProjectRole.VIEWER
    ).exists()


def test_adding_a_project_user_requires_a_redirect_uri(
    api, authenticate, project_admin, project, user_factory
):
    other = user_factory("no-redirect@example.org")
    authenticate(project_admin)

    response = api.post(
        f"/projects/{project.pk}/users",
        {"user_id": str(other.pk), "role": ProjectRole.VIEWER.value, "force_role": True},
    )

    assert response.status_code == 400
    assert response.json()["error"] == "redirect_uri is required for acceptance link"


def test_adding_a_project_user_by_invite_sends_mail(
    api, authenticate, project_admin, project, user_factory, mailoutbox
):
    other = user_factory("invited@example.org")
    authenticate(project_admin)

    response = api.post(
        f"/projects/{project.pk}/users",
        {
            "user_id": str(other.pk),
            "role": "project-contributor",
            "redirect_uri": "https://app.example.org",
        },
    )

    assert response.status_code == 200
    assert response.json()["message"] == "Invitation email sent successfully"
    (message,) = mailoutbox
    assert message.to == ["invited@example.org"]
    assert message.subject == "You've been invited to AGARI"
    assert "/accept-invite-project" in message.body
    assert message.alternatives


def test_removing_a_project_user_reports_the_roles_removed(
    api, authenticate, project_admin, project, user_factory
):
    other = user_factory("removable-project@example.org")
    add_project_member(project, other, ProjectRole.VIEWER)
    authenticate(project_admin)

    response = api.delete(f"/projects/{project.pk}/users/{other.pk}")

    assert response.status_code == 200
    assert response.json()["removed_roles"] == [ProjectRole.VIEWER.value]


def test_removing_a_non_member_is_a_benign_message(
    api, authenticate, project_admin, project, user_factory
):
    other = user_factory("not-a-member@example.org")
    authenticate(project_admin)

    response = api.delete(f"/projects/{project.pk}/users/{other.pk}")

    assert response.status_code == 200
    assert response.json() == {"message": "User was not associated with the project"}


def test_the_single_member_lookup_answers_with_one_membership(
    api, authenticate, project_admin, project
):
    authenticate(project_admin)

    payload = api.get(f"/projects/{project.pk}/members/{project_admin.pk}").json()

    assert payload["role"] == ProjectRole.ADMIN.value
    assert payload["user"]["user_id"] == str(project_admin.pk)


# ---------------------------------------------------------------------------
# invitations
# ---------------------------------------------------------------------------


def test_a_project_invite_can_be_listed_and_revoked(
    api, authenticate, project_admin, project, user_factory
):
    invitee = user_factory("pending-invite@example.org")
    authenticate(project_admin)
    api.post(
        f"/projects/{project.pk}/users",
        {
            "user_id": str(invitee.pk),
            "role": "project-viewer",
            "redirect_uri": "https://app.example.org",
        },
    )

    pending = api.get(f"/invites/project/{project.pk}").json()

    assert [invite["user_id"] for invite in pending] == [str(invitee.pk)]
    assert pending[0]["invite_role"] == "project-viewer"

    revoked = api.delete(f"/invites/project/{project.pk}")
    assert revoked.status_code == 200
    assert revoked.json()["revoked"] == 1
    assert api.get(f"/invites/project/{project.pk}").json() == []


def test_revoking_one_project_invite_by_user_id(
    api, authenticate, project_admin, project, user_factory
):
    invitee = user_factory("one-invite@example.org")
    authenticate(project_admin)
    api.post(
        f"/projects/{project.pk}/users",
        {
            "user_id": str(invitee.pk),
            "role": "project-viewer",
            "redirect_uri": "https://app.example.org",
        },
    )

    response = api.delete(f"/invites/project/{project.pk}/{invitee.pk}")

    assert response.status_code == 200
    assert response.json()["user_id"] == str(invitee.pk)


def test_revoking_a_missing_invite_is_404(api, authenticate, project_admin, project):
    authenticate(project_admin)

    assert api.delete(f"/invites/project/{project.pk}").status_code == 404
    assert api.delete(f"/invites/project/{project.pk}/{uuid.uuid4()}").status_code == 404


def test_listing_invites_requires_a_permission(api, authenticate, plain_user, project):
    authenticate(plain_user)

    assert api.get(f"/invites/project/{project.pk}").status_code == 403


def test_accepting_a_project_invite_grants_the_membership(
    api, authenticate, project_admin, project, user_factory
):
    from apps.projects.models import ProjectMembership

    invitee = user_factory("acceptor@example.org")
    authenticate(project_admin)
    issued = api.post(
        f"/projects/{project.pk}/users",
        {
            "user_id": str(invitee.pk),
            "role": ProjectRole.CONTRIBUTOR.value,
            "redirect_uri": "https://app.example.org",
        },
    ).json()

    assert "link" not in issued
    response = api.post(
        f"/invites/project/{_token_from_link(_mailed_link('acceptor@example.org'))}/accept"
    )

    assert response.status_code == 200
    assert ProjectMembership.objects.filter(
        user=invitee, project=project, role=ProjectRole.CONTRIBUTOR
    ).exists()


def test_accepting_an_invite_twice_is_refused(
    api, authenticate, project_admin, project, user_factory
):
    invitee = user_factory("twice@example.org")
    authenticate(project_admin)
    api.post(
        f"/projects/{project.pk}/users",
        {
            "user_id": str(invitee.pk),
            "role": ProjectRole.VIEWER.value,
            "redirect_uri": "https://app.example.org",
        },
    ).json()
    token = _token_from_link(_mailed_link("twice@example.org"))
    api.post(f"/invites/project/{token}/accept")

    response = api.post(f"/invites/project/{token}/accept")

    assert response.status_code >= 400


def test_accepting_a_bogus_invite_token_is_refused(api):
    assert api.post("/invites/project/not-a-real-token/accept").status_code >= 400


def test_an_invite_token_is_never_stored_in_the_clear(api, authenticate, system_admin):
    authenticate(system_admin)
    api.post("/users/", {"email": "hashed@example.org", "redirect_uri": "https://app.example.org"})
    token = _token_from_link(_mailed_link("hashed@example.org"))

    invitation = Invitation.objects.get(email="hashed@example.org", invitation_type="login")
    assert invitation.token_hash != token
    assert invitation.token_hash == hash_token(token)


def test_a_magic_link_signs_the_created_account_in(api, authenticate, system_admin):
    from apps.accounts.models import User

    authenticate(system_admin)
    api.post("/users/", {"email": "magic@example.org", "redirect_uri": "https://app.example.org"})
    token = _token_from_link(_mailed_link("magic@example.org"))

    response = api.post(f"/invites/login/{token}/accept")

    assert response.status_code == 200
    body = response.json()
    assert body["message"] == "Signed in successfully"
    assert body["email"] == "magic@example.org"
    assert body["access_token"]
    assert User.objects.filter(email="magic@example.org").exists()


def test_a_magic_link_cannot_be_replayed(api, authenticate, system_admin):
    authenticate(system_admin)
    api.post("/users/", {"email": "replay@example.org", "redirect_uri": "https://app.example.org"})
    token = _token_from_link(_mailed_link("replay@example.org"))
    api.post(f"/invites/login/{token}/accept")

    assert api.post(f"/invites/login/{token}/accept").status_code >= 400


def test_a_disabled_account_cannot_use_a_magic_link(api, authenticate, system_admin, user_factory):
    user = user_factory("disabled-link@example.org", is_active=False)
    authenticate(system_admin)
    api.post("/users/", {"email": user.email, "redirect_uri": "https://app.example.org"})
    token = _token_from_link(_mailed_link(user.email))

    response = api.post(f"/invites/login/{token}/accept")

    assert response.status_code == 403
    assert response.json()["error"] == "This account has been disabled"


def test_an_email_change_is_confirmed_through_the_token(api, authenticate, plain_user):
    authenticate(plain_user)
    response = api.put(
        "/users/email",
        {"new_email": "confirmed@example.org", "redirect_uri": "https://app.example.org"},
    )
    assert "link" not in response.json()
    # Today the confirmation is mailed to the *current* address (a known gap the
    # UAT records as PROF-02); either way it is no longer in the response.
    token = _token_from_link(_mailed_link(plain_user.email))

    result = api.post(f"/invites/email/{token}/confirm")

    assert result.status_code == 200
    assert result.json()["message"] == "User changed email successfully"
    plain_user.refresh_from_db()
    assert plain_user.email == "confirmed@example.org"


def test_an_org_invite_is_accepted_into_the_organisation(
    api, authenticate, org_owner, organisation, user_factory
):
    from apps.organisations.models import OrganisationMembership

    invitee = user_factory("org-acceptor@example.org")
    authenticate(org_owner)
    issued = api.post(
        f"/organisations/{organisation.pk}/members",
        {
            "user_id": str(invitee.pk),
            "role": OrgRole.CONTRIBUTOR.value,
            "redirect_uri": "https://app.example.org",
        },
    ).json()
    assert "link" not in issued
    token = _token_from_link(_mailed_link("org-acceptor@example.org"))

    response = api.post(f"/invites/organisation/{token}/accept")

    assert response.status_code == 200
    assert OrganisationMembership.objects.filter(
        user=invitee, organisation=organisation, role=OrgRole.CONTRIBUTOR
    ).exists()


# ---------------------------------------------------------------------------
# activity and search
# ---------------------------------------------------------------------------


def test_the_activity_log_is_scoped_to_the_resource(
    api, authenticate, project_admin, submission, project
):
    from apps.activity.services import log_event

    log_event(
        "submission_created", submission.pk, {"submission_name": "Batch 1"}, user=project_admin
    )
    log_event("project_updated", project.pk, {"submission_name": "other"}, user=project_admin)
    authenticate(project_admin)

    payload = api.get(f"/activity-log/{submission.pk}").json()

    assert all(entry["resource_id"] == str(submission.pk) for entry in payload["logs"])
    entry = next(e for e in payload["logs"] if e["log_type"] == "submission_created")
    assert entry["entry"]["submission_name"] == "Batch 1"
    assert entry["entry"]["action_email"] == project_admin.email


def test_the_activity_log_denies_a_stranger(api, authenticate, plain_user, project):
    authenticate(plain_user)

    assert api.get(f"/activity-log/{project.pk}").status_code == 403


def test_the_activity_log_pages(api, authenticate, project_admin, project):
    from apps.activity.services import log_event

    for index in range(3):
        log_event("file_uploaded", project.pk, {"n": index})
    authenticate(project_admin)

    payload = api.get(f"/activity-log/{project.pk}?page=1&limit=2").json()

    assert len(payload["logs"]) == 2
    assert payload["pagination"]["total_pages"] == 2
    assert payload["pagination"]["has_next"] is True


def test_the_activity_log_rejects_a_bad_page(api, authenticate, project_admin, project):
    authenticate(project_admin)

    assert api.get(f"/activity-log/{project.pk}?page=abc").status_code == 400


def test_search_requires_a_body(api, authenticate, plain_user, search):
    authenticate(plain_user)

    assert api.post("/search/", {}).status_code == 400


def test_search_strips_the_keyword_suffix_and_applies_the_access_filter(
    api, authenticate, plain_user, search
):
    authenticate(plain_user)

    response = api.post("/search/", {"query": {"term": {"name.keyword": "abc"}}})

    assert response.status_code == 200
    assert ".keyword" not in str(search.search_body)
    assert "bool" in search.search_body["query"]


def test_search_drops_the_arranger_missing_bucket_flag(api, authenticate, plain_user, search):
    authenticate(plain_user)

    response = api.post(
        "/search/",
        {
            "size": 0,
            "aggs": {
                "country": {"terms": {"field": "geo_loc_name_country", "missing_bucket": True}}
            },
        },
    )

    assert response.status_code == 200
    assert "missing_bucket" not in str(search.search_body)


def test_search_returns_the_cluster_response_verbatim(api, authenticate, plain_user, search):
    search.search_response = {"hits": {"total": {"value": 1}, "hits": [{"_id": "abc"}]}}
    authenticate(plain_user)

    payload = api.post("/search/", {"query": {"match_all": {}}}).json()

    assert payload == {"hits": {"total": {"value": 1}, "hits": [{"_id": "abc"}]}}


def test_search_reports_unavailable_elasticsearch(api, authenticate, plain_user):
    authenticate(plain_user)

    response = api.post("/search/", {"query": {"match_all": {}}})

    assert response.status_code == 503
    assert "Search error" in response.json()["error"]


def test_reindex_requires_a_system_admin(api, authenticate, plain_user):
    authenticate(plain_user)

    assert api.post("/search/reindex").status_code == 403


def test_reindex_walks_the_isolates_in_batches(api, authenticate, system_admin, search, submission):
    from apps.submissions.models import Isolate

    Isolate.objects.create(submission=submission, isolate_id="ISO-1", object_id=uuid.uuid4())
    authenticate(system_admin)

    payload = api.post("/search/reindex").json()

    assert payload["processed"] == 1
    assert payload["reindexed"] == 1
    assert payload["progress"]["next_offset"] is None
    assert payload["has_more"] is False
    assert payload["progress"]["percent"] == 100.0


def test_reindex_rejects_bad_paging(api, authenticate, system_admin, search):
    authenticate(system_admin)

    assert api.post("/search/reindex?batch_size=abc").status_code == 400
    assert api.post("/search/reindex?offset=-1").status_code == 400


def test_reindex_reports_the_backend_as_unavailable(api, authenticate, system_admin):
    authenticate(system_admin)

    assert api.post("/search/reindex").status_code == 503


def test_reindex_of_one_submission_is_scoped(api, authenticate, system_admin, search, submission):
    from apps.submissions.models import Isolate

    Isolate.objects.create(submission=submission, isolate_id="ISO-9", object_id=uuid.uuid4())
    authenticate(system_admin)

    payload = api.post(f"/search/reindex/{submission.pk}").json()

    assert payload["submission_id"] == str(submission.pk)
    assert payload["reindexed"] == 1


# ---------------------------------------------------------------------------
# admin/jobs
# ---------------------------------------------------------------------------


def test_admin_stats_describe_the_platform(api, authenticate, system_admin, submission):
    authenticate(system_admin)

    payload = api.get("/admin/stats").json()

    assert payload["total_projects"] == 1
    assert payload["total_submissions"] == 1
    assert payload["total_pathogens"] == 1
    assert "total_users" in payload
    assert "jobs" in payload


def test_admin_stats_requires_a_system_admin(api, authenticate, plain_user):
    authenticate(plain_user)

    assert api.get("/admin/stats").status_code == 403


def test_admin_jobs_lists_the_task_rows(api, authenticate, system_admin):
    authenticate(system_admin)

    payload = api.get("/admin/jobs").json()

    assert set(payload) == {"jobs", "total"}


def test_admin_jobs_rejects_a_bad_limit(api, authenticate, system_admin):
    authenticate(system_admin)

    response = api.get("/admin/jobs?limit=abc")

    assert response.status_code == 400
    assert response.json()["error"] == "limit must be an integer"


def test_admin_jobs_detail_is_404_for_an_unknown_job(api, authenticate, system_admin):
    authenticate(system_admin)

    assert api.get(f"/admin/jobs/{uuid.uuid4()}").status_code == 404


# ---------------------------------------------------------------------------
# the RBAC wiring itself
# ---------------------------------------------------------------------------


def test_sync_roles_is_idempotent_under_pytest(roles_synced):
    assert sync_roles().changed is False


def test_the_system_admin_group_is_what_lets_a_delegate_administer(
    api, authenticate, user_factory, roles_synced
):
    from apps.accounts.models import User

    delegate = user_factory("delegate@example.org")
    delegate.groups.add(Group.objects.get(name=SYSTEM_ADMIN_GROUP))
    assert User.objects.get(pk=delegate.pk).is_system_admin is True

    authenticate(delegate)
    assert api.get("/admin/stats").status_code == 200


def test_a_superuser_is_a_system_admin(api, authenticate, superuser):
    authenticate(superuser)

    assert api.get("/admin/stats").status_code == 200


def test_a_public_project_is_readable_by_any_authenticated_user(
    api, authenticate, plain_user, user_factory, organisation, pathogen
):
    from apps.projects.models import Project

    project = Project.objects.create(
        name="Open project",
        organisation=organisation,
        pathogen=pathogen,
        privacy=Privacy.PUBLIC,
        user=user_factory("public-creator@example.org"),
    )
    authenticate(plain_user)

    response = api.get(f"/projects/{project.pk}/submissions2")

    assert response.status_code == 200


# ---------------------------------------------------------------------------
# pathogens and schemas
# ---------------------------------------------------------------------------


def test_pathogen_listing_is_public(api, pathogen):
    payload = api.get("/pathogens/").json()

    assert [row["name"] for row in payload] == ["Escherichia coli"]
    assert payload[0]["schema_name"] == "default"
    assert payload[0]["schema_version"] == 1


def test_pathogen_detail_is_public(api, pathogen):
    payload = api.get(f"/pathogens/{pathogen.pk}").json()

    assert payload["id"] == str(pathogen.pk)
    assert payload["schema_id"] == str(pathogen.schema_id)


def test_pathogen_detail_is_404_for_an_unknown_id(api):
    assert api.get(f"/pathogens/{uuid.uuid4()}").status_code == 404


def test_creating_a_pathogen_needs_a_system_admin(api, authenticate, plain_user):
    authenticate(plain_user)

    response = api.post("/pathogens/", {"name": "Vibrio", "scientific_name": "V. cholerae"})

    assert response.status_code == 403


def test_creating_a_pathogen_validates_the_body(api, authenticate, system_admin):
    authenticate(system_admin)

    assert api.post("/pathogens/", {}).status_code == 400
    assert api.post("/pathogens/", {"name": "Vibrio"}).status_code == 400

    response = api.post("/pathogens/", {"name": "Vibrio", "scientific_name": "V. cholerae"})

    assert response.status_code == 201
    assert response.json()["message"] == "Pathogen created successfully"


def test_a_duplicate_pathogen_name_is_a_conflict(api, authenticate, system_admin, pathogen):
    authenticate(system_admin)

    response = api.post(
        "/pathogens/", {"name": pathogen.name, "scientific_name": pathogen.scientific_name}
    )

    assert response.status_code == 409
    assert "already exists" in response.json()["error"]


def test_updating_a_pathogen_can_select_the_active_schema(
    api, authenticate, system_admin, pathogen
):
    """Regression: the client selects a schema with ``schema_id`` (legacy field)."""
    from apps.pathogens.models import Schema

    second = Schema.objects.create(
        pathogen=pathogen, name="extended", schema={"type": "object", "properties": {}}
    )
    authenticate(system_admin)

    response = api.put(f"/pathogens/{pathogen.pk}", {"schema_id": str(second.pk)})

    assert response.status_code == 200
    pathogen.refresh_from_db()
    assert pathogen.schema_id == second.pk
    assert response.json()["pathogen"]["schema_id"] == str(second.pk)
    assert response.json()["pathogen"]["schema_name"] == "extended"
    assert response.json()["pathogen"]["schema_version"] == 2


def test_creating_a_pathogen_can_select_the_active_schema(
    api, authenticate, system_admin, pathogen
):
    from apps.pathogens.models import Schema

    schema = Schema.objects.create(
        pathogen=pathogen, name="other", schema={"type": "object", "properties": {}}
    )
    authenticate(system_admin)

    response = api.post(
        "/pathogens/",
        {"name": "Vibrio", "scientific_name": "V. cholerae", "schema_id": str(schema.pk)},
    )

    assert response.status_code == 201
    assert response.json()["pathogen"]["schema_id"] == str(schema.pk)


def test_updating_a_pathogen_with_an_unknown_schema_is_rejected(
    api, authenticate, system_admin, pathogen
):
    authenticate(system_admin)

    response = api.put(f"/pathogens/{pathogen.pk}", {"schema_id": str(uuid.uuid4())})

    assert response.status_code == 400


def test_a_pathogen_with_schemas_cannot_be_hard_deleted(api, authenticate, system_admin, pathogen):
    authenticate(system_admin)

    response = api.delete(f"/pathogens/{pathogen.pk}?hard=true")

    assert response.status_code == 400
    assert "schema(s) are still associated" in response.json()["error"]


def test_a_pathogen_can_be_soft_deleted_and_restored(api, authenticate, system_admin, pathogen):
    authenticate(system_admin)

    response = api.delete(f"/pathogens/{pathogen.pk}")

    assert response.status_code == 200
    assert response.json()["delete_type"] == "soft"
    assert api.get("/pathogens/").json() == []

    restored = api.post(f"/pathogens/{pathogen.pk}/restore")

    assert restored.status_code == 200
    assert [row["id"] for row in api.get("/pathogens/").json()] == [str(pathogen.pk)]


def _schema_upload(api, pathogen, *, name="second", body=None, metadata=None):
    metadata = (
        metadata
        if metadata is not None
        else {
            "name": name,
            "description": "uploaded",
            "pathogen_id": str(pathogen.pk),
        }
    )
    return api.post(
        "/schemas/",
        {
            "metadata": json.dumps(metadata),
            "file": SimpleUploadedFile(
                "schema.json",
                json.dumps(
                    body if body is not None else {"type": "object", "properties": {}}
                ).encode(),
                content_type="application/json",
            ),
        },
        format="multipart",
    )


def test_schema_listing_is_public(api, pathogen):
    payload = api.get("/schemas/").json()

    assert [row["name"] for row in payload] == ["default"]
    assert payload[0]["pathogen_id"] == str(pathogen.pk)


def test_schema_listing_can_be_filtered_by_pathogen(api, pathogen):
    assert api.get(f"/schemas/?pathogen_id={pathogen.pk}").json()[0]["name"] == "default"
    assert api.get(f"/schemas/?pathogen_id={uuid.uuid4()}").json() == []


def test_schema_detail_is_public(api, pathogen):
    payload = api.get(f"/schemas/{pathogen.schema_id}").json()

    assert payload["name"] == "default"
    assert payload["schema"]["type"] == "object"


def test_uploading_a_schema_needs_a_system_admin(api, authenticate, plain_user, pathogen):
    authenticate(plain_user)

    assert _schema_upload(api, pathogen).status_code == 403


def test_uploading_a_schema_versions_it(api, authenticate, system_admin, pathogen):
    from apps.pathogens.models import Schema

    authenticate(system_admin)

    response = _schema_upload(api, pathogen)

    assert response.status_code == 201
    assert response.json()["schema"]["version"] == 2
    assert Schema.objects.filter(pathogen=pathogen).count() == 2


def test_uploading_a_schema_requires_metadata_and_a_file(api, authenticate, system_admin):
    authenticate(system_admin)

    assert api.post("/schemas/", {"metadata": "{}"}, format="multipart").status_code == 400


def test_uploading_a_schema_validates_the_metadata(api, authenticate, system_admin, pathogen):
    authenticate(system_admin)

    missing_name = _schema_upload(api, pathogen, metadata={"pathogen_id": str(pathogen.pk)})
    unknown_pathogen = _schema_upload(
        api, pathogen, metadata={"name": "x", "pathogen_id": str(uuid.uuid4())}
    )

    assert missing_name.status_code == 400
    assert unknown_pathogen.status_code == 404


def test_uploading_a_schema_rejects_a_non_json_file(api, authenticate, system_admin, pathogen):
    authenticate(system_admin)

    response = api.post(
        "/schemas/",
        {
            "metadata": json.dumps({"name": "bad", "pathogen_id": str(pathogen.pk)}),
            "file": SimpleUploadedFile("schema.json", b"not json", content_type="application/json"),
        },
        format="multipart",
    )

    assert response.status_code == 400
    assert "Invalid JSON" in response.json()["error"]
