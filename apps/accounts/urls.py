"""URL patterns owned by ``apps.accounts``."""

from __future__ import annotations

from django.urls import path, re_path

from . import keycloak_api, views

#: Mounted at ``/info/`` (after ``apps.core.urls.info_urlpatterns``).
info_urlpatterns = [
    path("whoami", views.WhoAmIView.as_view(), name="whoami"),
    path("userid", views.UserIDByEmailView.as_view(), name="userid-by-email"),
]

#: Mounted at ``/users/``.
user_urlpatterns = [
    path("token", views.TokenObtainPairView.as_view(), name="token-obtain"),
    path("refresh-token", views.TokenRefreshView.as_view(), name="token-refresh"),
    path("email", views.UserEmailChangeView.as_view(), name="user-email-change"),
    path("password", views.PasswordChangeView.as_view(), name="user-password-change"),
    path("", views.UserListCreateView.as_view(), name="user-list"),
    path("<uuid:user_id>", views.UserDetailView.as_view(), name="user-detail"),
    path("<uuid:user_id>/hard-delete", views.UserHardDeleteView.as_view(), name="user-hard-delete"),
    path("<uuid:user_id>/roles", views.UserRolesView.as_view(), name="user-roles"),
]

#: Mounted at the site root; replaces Keycloak. There is no realm — AGARI is a
#: single-tenant system, so the OIDC surface lives directly under ``SITE_URL``.
oidc_urlpatterns = [
    path(
        ".well-known/openid-configuration",
        keycloak_api.OpenIDConfigurationView.as_view(),
        name="openid-discovery",
    ),
    path(
        "protocol/openid-connect/token",
        keycloak_api.TokenView.as_view(),
        name="oidc-token",
    ),
    path(
        "protocol/openid-connect/token/introspect",
        keycloak_api.IntrospectView.as_view(),
        name="oidc-introspect",
    ),
    path(
        "protocol/openid-connect/userinfo",
        keycloak_api.UserInfoView.as_view(),
        name="oidc-userinfo",
    ),
    path(
        "protocol/openid-connect/certs",
        keycloak_api.CertsView.as_view(),
        name="oidc-certs",
    ),
    path(
        "magic-link",
        keycloak_api.MagicLinkView.as_view(),
        name="magic-link",
    ),
    # Any other OIDC path (``logout`` included) answers in Keycloak's error shape.
    re_path(
        r"^protocol/openid-connect/.*$",
        keycloak_api.OIDCCatchAllView.as_view(),
        name="oidc-catch-all",
    ),
]
