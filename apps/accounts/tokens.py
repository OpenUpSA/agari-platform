"""Token claim construction.

The SimpleJWT tokens the React client receives and the payloads served from
``/protocol/openid-connect/token`` are built from the same claim builder, so a
token obtained one way is valid the other way and carries identical
authorisation data.

The claim names are the contract the frontend and the Song/Score integrations
understand:

===========================  ==================================================
Claim                        Meaning
===========================  ==================================================
``sub``                      user id (UUID)
``preferred_username``       username (defaults to email)
``email``, ``name``, ...     user profile
``organisation_id``          list of organisation ids the user belongs to
``project-admin`` etc.       project ids per project role
===========================  ==================================================

Roles are *not* part of the token: clients read them from ``/info/whoami``, which
is backed by the RBAC tables.
"""

from __future__ import annotations

from datetime import timedelta
from functools import lru_cache
from typing import Any

from django.conf import settings
from rest_framework_simplejwt import settings as simplejwt_settings
from rest_framework_simplejwt.backends import TokenBackend
from rest_framework_simplejwt.tokens import AccessToken, RefreshToken

from apps.core.enums import ProjectRole
from apps.core.rbac import project_ids_for_user

from .models import User

__all__ = [
    "AgariAccessToken",
    "AgariRefreshToken",
    "access_token_lifetime",
    "build_id_token",
    "build_user_claims",
    "keycloak_token_payload",
    "token_backend",
]


@lru_cache(maxsize=8)
def _backend(
    algorithm: str,
    signing_key: str | None,
    verifying_key: str | None,
    audience: Any,
    issuer: str | None,
    jwk_url: str | None,
    leeway: Any,
    json_encoder: Any,
) -> TokenBackend:
    return AgariTokenBackend(
        algorithm,
        signing_key,
        verifying_key,
        audience,
        issuer,
        jwk_url,
        leeway,
        json_encoder,
    )


def token_backend() -> TokenBackend:
    """The shared token backend, rebuilt whenever ``SIMPLE_JWT`` changes.

    SimpleJWT builds its backend once at import time, and re-binds
    ``settings.api_settings`` — rather than mutating it — when the setting
    changes, so the module is read here instead of the object. Keeping the
    values as the cache key keeps tokens consistent with ``override_settings``
    in tests and with a key rotation on deploy.
    """
    jwt_settings = simplejwt_settings.api_settings
    return _backend(
        jwt_settings.ALGORITHM,
        jwt_settings.SIGNING_KEY,
        jwt_settings.VERIFYING_KEY,
        jwt_settings.AUDIENCE,
        jwt_settings.ISSUER,
        jwt_settings.JWK_URL,
        jwt_settings.LEEWAY,
        jwt_settings.JSON_ENCODER,
    )


class AgariTokenBackend(TokenBackend):
    """Token backend that stamps the JWKS key id into the JOSE header.

    Keycloak always set a ``kid``; verifiers built against it (Song, Score, the
    React client) look one up in the JWKS document. SimpleJWT does not emit one,
    so it is added here, using the same RFC 7638 thumbprint we publish.
    """

    def encode(self, payload: dict[str, Any]) -> str:  # noqa: D102 - see class docstring
        import jwt

        jwt_payload = payload.copy()
        if self.audience is not None:
            jwt_payload["aud"] = self.audience
        if self.issuer is not None:
            jwt_payload["iss"] = self.issuer

        token = jwt.encode(
            jwt_payload,
            self.prepared_signing_key,
            algorithm=self.algorithm,
            headers=self.jose_headers,
            json_encoder=self.json_encoder,
        )
        return token.decode("utf-8") if isinstance(token, bytes) else token

    @property
    def jose_headers(self) -> dict[str, str]:
        """``kid`` is only meaningful for asymmetric keys (HS256 has no JWKS)."""
        key_id_value = getattr(settings, "JWT_KEY_ID", "")
        return {"kid": key_id_value} if key_id_value else {}


class AgariTokenMixin:
    """Routes encoding and decoding through :func:`token_backend`."""

    @property
    def token_backend(self) -> TokenBackend:
        return token_backend()


class AgariAccessToken(AgariTokenMixin, AccessToken):
    """Access token with a JWKS-matching ``kid`` header."""


class AgariRefreshToken(AgariTokenMixin, RefreshToken):
    """Refresh token (and the access tokens it mints) with the same header."""

    access_token_class = AgariAccessToken


def access_token_lifetime() -> timedelta:
    return settings.SIMPLE_JWT["ACCESS_TOKEN_LIFETIME"]


#: JWT bookkeeping claims. ``attributes`` must never set these: a stored
#: ``exp`` or ``token_type`` would be copied into every token the user gets.
_RESERVED_CLAIMS = frozenset(
    {"sub", "exp", "iat", "nbf", "jti", "iss", "aud", "azp", "typ", "token_type", "user_id"}
)


def build_user_claims(user: User) -> dict[str, Any]:
    """Authorisation + profile claims shared by every token we issue.

    Free-form ``attributes`` go first, so the computed claims (``email``,
    ``groups``, the project-role lists, ...) always win over a stored value
    of the same name.
    """
    project_attributes = {f"{role.value}": project_ids_for_user(user, role) for role in ProjectRole}
    extra = {
        key: value for key, value in (user.attributes or {}).items() if key not in _RESERVED_CLAIMS
    }
    return {
        **extra,
        "sub": str(user.pk),
        "preferred_username": user.username,
        "email": user.email,
        "email_verified": True,
        "name": user.name,
        "surname": user.surname,
        "given_name": user.name,
        "family_name": user.surname,
        "title": user.title,
        "bio": user.bio,
        "preferences": user.preferences,
        "accepted_terms": user.accepted_terms,
        "accepted_governance": user.accepted_governance,
        "organisation_id": user.organisation_ids(),
        "groups": [str(name) for name in user.groups.values_list("name", flat=True)],
        **project_attributes,
    }


def build_id_token(user: User) -> str:
    """Mint the OIDC ``id_token`` Keycloak used to return alongside the pair.

    The SPA only ever decoded it for the profile, so it carries the same claims
    as the access token with an ``ID`` token type.
    """
    token = AgariAccessToken.for_user(user)
    token["token_type"] = "ID"
    for key, value in build_user_claims(user).items():
        if key != "sub":
            token[key] = value
    return str(token)


def keycloak_token_payload(claims: dict[str, Any]) -> dict[str, Any]:
    """Reshape simple claims into a Keycloak ``/token`` response body."""
    expires_in = int(access_token_lifetime().total_seconds())
    refresh_lifetime = settings.SIMPLE_JWT["REFRESH_TOKEN_LIFETIME"]
    return {
        "access_token": claims.pop("access_token", ""),
        "expires_in": expires_in,
        "refresh_expires_in": int(refresh_lifetime.total_seconds()),
        "refresh_token": claims.pop("refresh_token", ""),
        "token_type": "Bearer",
        "not-before-policy": 0,
        "session_state": claims.get("jti", ""),
        "scope": "openid profile email",
        "id_token": claims.pop("id_token", ""),
        **claims,
    }


def openid_configuration() -> dict[str, Any]:
    """Body for ``GET /.well-known/openid-configuration``.

    The issuer is ``SITE_URL``: AGARI is single-tenant, so there is no realm to
    namespace it with.
    """
    issuer = settings.SITE_URL
    return {
        "issuer": issuer,
        "authorization_endpoint": f"{issuer}/protocol/openid-connect/auth",
        "token_endpoint": f"{issuer}/protocol/openid-connect/token",
        "introspection_endpoint": f"{issuer}/protocol/openid-connect/token/introspect",
        "userinfo_endpoint": f"{issuer}/protocol/openid-connect/userinfo",
        "end_session_endpoint": f"{issuer}/protocol/openid-connect/logout",
        "jwks_uri": f"{issuer}/protocol/openid-connect/certs",
        "grant_types_supported": [
            "password",
            "authorization_code",
            "refresh_token",
            "urn:ietf:params:oauth:grant-type:token-exchange",
        ],
        "response_types_supported": ["code", "token", "id_token"],
        "subject_types_supported": ["public"],
        "id_token_signing_alg_values_supported": ["RS256", "HS256"],
        "token_endpoint_auth_methods_supported": [
            "client_secret_post",
            "client_secret_basic",
        ],
    }
