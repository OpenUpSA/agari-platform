"""OpenID Connect endpoints, served with Keycloak-shaped responses.

The React client, Song and Score are configured against a Keycloak realm, so
this module serves the subset of the OIDC surface they actually use. There is no
realm segment: AGARI is single-tenant, so everything sits directly under
``SITE_URL``.

=======================  =========================================================
Endpoint                 Notes
=======================  =========================================================
``GET  /.well-known/openid-configuration``  discovery document
``POST /protocol/openid-connect/token``     password / refresh_token /
                                            client_credentials / authorization_code
``POST /protocol/openid-connect/token/introspect``  RFC 7662 introspection
``GET  /protocol/openid-connect/userinfo``  Bearer-protected profile
``GET  /protocol/openid-connect/certs``     JWKS (RS256 in production)
``GET  /magic-link``                        replaces the Keycloak magic-link extension
=======================  =========================================================

``client_credentials`` signs in as a *service account*, so the token carries a
``sub`` and the API can authorise it — see
:mod:`apps.accounts.service_accounts`. It is off unless
``KEYCLOAK_CLIENT_CREDENTIALS_ENABLED`` is set, and then needs the client's own
secret. ``authorization_code`` is the magic-link
callback the SPA implements: the ``code`` it posts is the one-time sign-in token
from the emailed link, exchanged here for a session.

The interactive authorization-code flow (``/protocol/openid-connect/auth``) is
not implemented on purpose.
"""

from __future__ import annotations

import base64
import json
import logging
from typing import Any

from django.conf import settings
from django.contrib.auth import authenticate, get_user_model
from django.http import Http404
from django.utils.crypto import constant_time_compare
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError

from apps.core.drf import AgariPermissionMixin
from apps.invites.acceptance import accept_login_link

from .serializers import whoami_payload
from .service_accounts import ServiceAccountUnavailable, resolve_service_account
from .tokens import (
    AgariAccessToken,
    AgariRefreshToken,
    build_id_token,
    build_user_claims,
    keycloak_token_payload,
    openid_configuration,
)

logger = logging.getLogger(__name__)

User = get_user_model()

#: Clients that may mint tokens without a user (machine-to-machine) and without
#: proving a client secret. Kept for the Song/Score integrations in the Helm
#: stack, which were configured as *public* clients.
PUBLIC_CLIENT_TYPES = {"public"}


def _client_can_authenticate(request: Request) -> bool:
    """Best-effort client authentication for the token endpoint."""
    client_id = request.data.get("client_id") or request.POST.get("client_id")
    if not client_id:
        return True  # password/refresh grants are user-credential based

    if client_id in settings.KEYCLOAK_TRUSTED_CLIENT_IDS:
        return True
    secret = request.data.get("client_secret") or request.POST.get("client_secret")
    if secret:
        return secret in settings.KEYCLOAK_CLIENT_SECRETS.values()
    # No secret supplied: allowed only for the public clients we know about.
    return client_id in {settings.KEYCLOAK_CLIENT_ID, settings.KEYCLOAK_FRONTEND_CLIENT_ID}


class OpenIDConfigurationView(AgariPermissionMixin, APIView):
    """``GET /.well-known/openid-configuration`` — public discovery document."""

    public = True
    authentication_classes: list[Any] = []
    permission_classes = [AllowAny]

    def get(self, request: Request) -> Response:
        return Response(openid_configuration())


class TokenView(AgariPermissionMixin, APIView):
    """``POST /protocol/openid-connect/token``."""

    #: Public: credentials in the body are the authority, not an AGARI permission.
    public = True
    authentication_classes: list[Any] = []
    permission_classes = [AllowAny]

    def post(self, request: Request) -> Response:
        if not _client_can_authenticate(request):
            return Response(
                {"error": "invalid_client", "error_description": "Invalid client credentials"},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        grant_type = request.data.get("grant_type") or "password"

        if grant_type == "refresh_token":
            return self._refresh(request)
        if grant_type == "client_credentials":
            return self._client_credentials(request)
        if grant_type == "authorization_code":
            return self._authorization_code(request)
        if grant_type in {"password", "urn:ietf:params:oauth:grant-type:token-exchange"}:
            return self._password(request)
        return Response(
            {"error": "unsupported_grant_type", "error_description": f"Unsupported: {grant_type}"},
            status=status.HTTP_400_BAD_REQUEST,
        )

    def _user_token_body(
        self,
        user,
        *,
        azp: str | None = None,
        include_id_token: bool = True,
    ) -> dict[str, Any]:
        """The Keycloak ``/token`` response body for a signed-in user.

        Every grant that ends up with a user answers with this body, so an
        access token means the same thing whichever way it was obtained.
        """
        claims = build_user_claims(user)
        refresh = AgariRefreshToken.for_user(user)
        for key, value in claims.items():
            if key != "sub":
                refresh[key] = value
                refresh.access_token[key] = value
        if azp:
            refresh["azp"] = azp
            refresh.access_token["azp"] = azp

        body: dict[str, Any] = {
            **claims,
            "access_token": str(refresh.access_token),
            "refresh_token": str(refresh),
            "jti": str(refresh.get("jti", "")),
        }
        if include_id_token:
            body["id_token"] = build_id_token(user)
        return keycloak_token_payload(body)

    def _password(self, request: Request) -> Response:
        # Keycloak's own field is ``username``; the legacy SPA posted ``email``.
        username = request.data.get("username") or request.data.get("email")
        password = request.data.get("password")
        if not username or not password:
            return Response(
                {
                    "error": "invalid_grant",
                    "error_description": "username and password are required",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        user = authenticate(request, username=username, password=password)
        if user is None:
            # ``ModelBackend`` refuses inactive users outright, so the two cases
            # Keycloak distinguished have to be told apart here.
            candidate = User.all_objects.filter(email__iexact=username).first()
            if (
                candidate is not None
                and not candidate.is_active
                and candidate.check_password(password)
            ):
                return Response(
                    {"error": "invalid_grant", "error_description": "Account disabled"},
                    status=status.HTTP_401_UNAUTHORIZED,
                )
            return Response(
                {
                    "error": "invalid_grant",
                    "error_description": "Invalid user credentials",
                },
                status=status.HTTP_401_UNAUTHORIZED,
            )
        if not user.is_active:
            return Response(
                {"error": "invalid_grant", "error_description": "Account disabled"},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        claims = build_user_claims(user)
        refresh = AgariRefreshToken.for_user(user)
        for key, value in claims.items():
            if key != "sub":
                refresh[key] = value
                refresh.access_token[key] = value
        user.record_seen()
        return Response(
            keycloak_token_payload(
                {
                    **claims,
                    "access_token": str(refresh.access_token),
                    "refresh_token": str(refresh),
                    "id_token": build_id_token(user),
                    "jti": str(refresh.get("jti", "")),
                }
            )
        )

    def _refresh(self, request: Request) -> Response:
        raw = request.data.get("refresh_token")
        if not raw:
            return Response(
                {"error": "invalid_request", "error_description": "refresh_token is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            refresh = AgariRefreshToken(raw)
        except (TokenError, InvalidToken):
            return Response(
                {"error": "invalid_grant", "error_description": "Refresh token expired or invalid"},
                status=status.HTTP_401_UNAUTHORIZED,
            )
        user = User.all_objects.filter(pk=refresh.get("sub"), deleted_at__isnull=True).first()
        if user is None or not user.is_active:
            return Response(
                {"error": "invalid_grant", "error_description": "User is no longer active"},
                status=status.HTTP_401_UNAUTHORIZED,
            )
        # Re-read authorisation claims so a role change takes effect on refresh.
        claims = build_user_claims(user)
        for key, value in claims.items():
            if key != "sub":
                refresh.access_token[key] = value
        return Response(
            keycloak_token_payload(
                {
                    **claims,
                    "access_token": str(refresh.access_token),
                    "refresh_token": str(refresh),
                    "id_token": build_id_token(user),
                    "jti": str(refresh.get("jti", "")),
                }
            )
        )

    def _client_credentials(self, request: Request) -> Response:
        """``grant_type=client_credentials`` — sign in as the client's service account.

        A machine token has to name a user, otherwise the API has nothing to
        authorise (Keycloak has the same rule: the grant authenticates the
        client's *service account*).
        """
        if not settings.KEYCLOAK_CLIENT_CREDENTIALS_ENABLED:
            return Response(
                {
                    "error": "unsupported_grant_type",
                    "error_description": "client_credentials is not enabled",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        client_id = request.data.get("client_id", "")
        if not client_id:
            return Response(
                {"error": "invalid_client", "error_description": "client_id is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        # A machine token acts with the service account's roles, so the client
        # must prove it is that client: its *own* secret, compared in constant
        # time. Being a trusted or public client id is not proof of anything —
        # those ids are compiled into the SPA.
        expected = settings.KEYCLOAK_CLIENT_SECRETS.get(client_id, "")
        presented = str(request.data.get("client_secret") or "")
        if not expected or not presented or not constant_time_compare(presented, expected):
            return Response(
                {"error": "invalid_client", "error_description": "Invalid client credentials"},
                status=status.HTTP_401_UNAUTHORIZED,
            )
        try:
            user = resolve_service_account(client_id)
        except ServiceAccountUnavailable as exc:
            logger.error("client_credentials refused for '%s': %s", client_id, exc)
            return Response(
                {
                    "error": "server_error",
                    "error_description": "The client's service account is unavailable",
                },
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )
        return Response(self._user_token_body(user, azp=client_id, include_id_token=False))

    def _authorization_code(self, request: Request) -> Response:
        """``grant_type=authorization_code`` — the emailed sign-in link's code.

        No ``/protocol/openid-connect/auth`` redirect is involved: the SPA's
        callback posts the ``code`` from ``FRONTEND_URL?code=<token>``, which is
        the one-time sign-in token. Single use, so a replayed code fails.
        """
        code = request.data.get("code")
        if not code:
            return Response(
                {"error": "invalid_request", "error_description": "code is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        user, error = accept_login_link(code)
        if error is not None:
            body, _ = error
            # A used, revoked or expired link is all ``invalid_grant`` to OAuth,
            # but the description is what the user gets to read.
            return Response(
                {
                    "error": "invalid_grant",
                    "error_description": body.get("error", "Invalid or expired code"),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(self._user_token_body(user, azp=request.data.get("client_id") or None))


class IntrospectView(AgariPermissionMixin, APIView):
    """``POST /protocol/openid-connect/token/introspect`` (RFC 7662)."""

    #: Public: protected by client credentials, not by an AGARI permission.
    public = True
    authentication_classes: list[Any] = []
    permission_classes = [AllowAny]

    def post(self, request: Request) -> Response:
        raw = request.data.get("token")
        if not raw:
            return Response({"active": False})

        try:
            token = AgariAccessToken(raw)
        except (TokenError, InvalidToken):
            return Response({"active": False})

        user = User.all_objects.filter(pk=token.get("sub"), deleted_at__isnull=True).first()
        if user is None:
            return Response({"active": False})

        return Response(
            {
                "active": user.is_active,
                "sub": str(user.pk),
                "email": user.email,
                "preferred_username": user.username,
                "exp": token.get("exp"),
                "iat": token.get("iat"),
                "jti": token.get("jti"),
                "typ": "Bearer",
                "client_id": token.get("azp"),
            }
        )


class UserInfoView(AgariPermissionMixin, APIView):
    """``GET /protocol/openid-connect/userinfo``."""

    authentication_required = True

    def get(self, request: Request) -> Response:
        payload = whoami_payload(request.user)
        return Response(
            {
                "sub": payload["user_id"],
                "preferred_username": payload["username"],
                "email": payload["email"],
                "email_verified": True,
                "name": payload["name"],
                "family_name": payload["surname"],
                "given_name": payload["name"],
                "organisation_id": payload["organisation_id"],
                **payload["attributes"],
            }
        )


class CertsView(AgariPermissionMixin, APIView):
    """``GET /protocol/openid-connect/certs`` — the JWKS document."""

    #: Public: verifiers must fetch this without credentials.
    public = True
    authentication_classes: list[Any] = []
    permission_classes = [AllowAny]

    def get(self, request: Request) -> Response:
        if not settings.JWT_SIGNING_ALGORITHM.startswith("RS"):
            # Symmetric keys are never published; an empty set is the honest answer.
            return Response(self._hs256_jwks())
        return Response(self._rs256_jwks(settings.JWT_PUBLIC_KEY, settings.JWT_KEY_ID))

    @staticmethod
    def _b64(value: int) -> str:
        length = (value.bit_length() + 7) // 8
        return base64.urlsafe_b64encode(value.to_bytes(length, "big")).decode().rstrip("=")

    def _rs256_jwks(self, public_key_pem: str, kid: str) -> dict[str, list[dict[str, str]]]:
        """Derive ``n``/``e`` from a PEM public key without an extra dependency."""
        try:
            from cryptography.hazmat.primitives.serialization import load_pem_public_key
        except ImportError:  # pragma: no cover - cryptography is a hard dependency
            return {"keys": []}

        key = load_pem_public_key(public_key_pem.encode())
        numbers = key.public_numbers()
        return {
            "keys": [
                {
                    "kty": "RSA",
                    "use": "sig",
                    "alg": "RS256",
                    "kid": kid,
                    "n": self._b64(numbers.n),
                    "e": self._b64(numbers.e),
                }
            ]
        }

    def _hs256_jwks(self) -> dict[str, list[dict[str, str]]]:
        """Symmetric keys are never published; the list is intentionally empty."""
        return {"keys": []}


class MagicLinkView(AgariPermissionMixin, APIView):
    """``GET /magic-link`` — replaces the Keycloak magic-link extension.

    System-administrator only: it answers with a working single-use sign-in URL
    for an arbitrary address, i.e. it lets the caller become that user. Nobody
    short of a system administrator (who can already do anything) may hold that.
    """

    agari_permission = "system_admin_access"

    def get(self, request: Request) -> Response:
        email = request.GET.get("email")
        redirect_uri = request.GET.get("redirect_uri")
        if not email or not redirect_uri:
            raise Http404

        from apps.invites.services import SignInNotAllowed, create_login_link

        try:
            link = create_login_link(
                email=email,
                redirect_uri=redirect_uri,
                expiration_seconds=int(request.GET.get("expiration_seconds", 600)),
                request=request,
            )
        except SignInNotAllowed as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response({"link": link.link, "user_id": link.user_id, "email": email})


@extend_schema(exclude=True)  # a wildcard fallback cannot be expressed in OpenAPI
class OIDCCatchAllView(AgariPermissionMixin, APIView):
    """Anything else under ``/protocol/openid-connect/`` returns a Keycloak-shaped error."""

    #: Public: the response is an error document; a client never sends a token here.
    public = True
    authentication_classes: list[Any] = []
    permission_classes = [AllowAny]

    def _unsupported(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        return Response(
            {
                "error": "not_found",
                "error_description": (
                    "This endpoint is not provided by AGARI. See /.well-known/openid-configuration"
                ),
            },
            status=status.HTTP_404_NOT_FOUND,
        )

    get = post = put = patch = delete = _unsupported


def jwks_document() -> str:  # pragma: no cover - helper for ops tooling
    return json.dumps(CertsView().get(None).data, indent=2)
