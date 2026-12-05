"""OpenAPI schema contributions for the accounts app.

drf-spectacular discovers extensions by importing them, so this module is
imported from :meth:`apps.accounts.apps.AccountsConfig.ready`.
"""

from __future__ import annotations

from typing import Any

from drf_spectacular.extensions import OpenApiAuthenticationExtension

from .authentication import AgariJWTAuthentication

__all__ = ["AgariJWTAuthenticationScheme"]


class AgariJWTAuthenticationScheme(OpenApiAuthenticationExtension):
    """Documents the bearer token clients send to the API."""

    target_class = AgariJWTAuthentication
    name = "jwtAuth"

    def get_security_definition(self, auto_schema: Any) -> dict[str, Any]:  # noqa: ARG002
        return {
            "type": "http",
            "scheme": "bearer",
            "bearerFormat": "JWT",
            "description": (
                "Access token from `/protocol/openid-connect/token`, in exchange "
                "for the code in an emailed sign-in link (there are no passwords). "
                "The `X-User-Id` header is only accepted "
                "when `AGARI_ALLOW_USER_ID_HEADER` is enabled."
            ),
        }
