"""Root URL configuration.

Everything is namespaced to match the legacy Flask blueprint prefixes so the
React client needs no changes:

===============  =================================================================
Prefix           Owner
===============  =================================================================
``/info/``       ``apps.core`` (health, permission registry) + ``apps.accounts``
``/pathogens/``  ``apps.pathogens``
``/schemas/``    ``apps.pathogens``
``/users/``      ``apps.accounts``
``/organisations/`` ``apps.organisations``
``/projects/``   ``apps.projects`` + ``apps.submissions``
``/search/``     ``apps.search``
``/download/``   ``apps.submissions``
``/invites/``    ``apps.invites``
``/activity-log/`` ``apps.activity``
``/admin/``      ``apps.jobs`` (``/stats``, ``/jobs``), then the Django admin
===============  =================================================================

There is no realm prefix: the OIDC surface Keycloak used to serve lives at
``/.well-known/openid-configuration``, ``/protocol/openid-connect/*`` and
``/magic-link`` (``apps.accounts.keycloak_api``).

``/admin/`` is shared on purpose: the AGARI admin API owns ``/admin/stats`` and
``/admin/jobs``, everything else falls through to the Unfold admin site. The
API routes are declared first, so they win.
"""

from __future__ import annotations

from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.http import JsonResponse
from django.urls import include, path

from apps.accounts import urls as accounts_urls
from apps.accounts.admin_sign_in import admin_login, admin_sign_in
from apps.activity import urls as activity_urls
from apps.core import urls as core_urls
from apps.core.docs import RedocView, SchemaView, SwaggerView
from apps.invites import urls as invites_urls
from apps.jobs import urls as jobs_urls
from apps.organisations import urls as organisations_urls
from apps.pathogens import urls as pathogens_urls
from apps.projects import urls as projects_urls
from apps.search import urls as search_urls
from apps.submissions import urls as submissions_urls


def root_view(request):
    """``GET /`` — a tiny discovery document."""
    return JsonResponse(
        {
            "name": "AGARI Platform API",
            "version": settings.VERSION,
            "documentation": "/docs/",
            "schema": "/api/schema/",
            "health": "/info/health",
            "admin": "/admin/",
        }
    )


urlpatterns = [
    path("", root_view, name="root"),
    # --- shared prefixes: order matters -----------------------------------
    path("info/", include(core_urls.info_urlpatterns)),
    path("info/", include(accounts_urls.info_urlpatterns)),
    path("pathogens/", include(pathogens_urls.urlpatterns)),
    path("schemas/", include(pathogens_urls.schema_urlpatterns)),
    path("users/", include(accounts_urls.user_urlpatterns)),
    path("organisations/", include(organisations_urls.urlpatterns)),
    path("projects/", include(projects_urls.urlpatterns)),
    path("projects/", include(submissions_urls.project_urlpatterns)),
    path("download/", include(submissions_urls.download_urlpatterns)),
    path("search/", include(search_urls.urlpatterns)),
    path("invites/", include(invites_urls.urlpatterns)),
    path("activity-log/", include(activity_urls.urlpatterns)),
    # No passwords: the admin signs in by emailed link (apps.accounts.admin_sign_in).
    path("admin/login/", admin_login, name="admin_login"),
    path("admin/sign-in", admin_sign_in, name="admin_sign_in"),
    # AGARI admin API must be declared before the Django admin catch-all.
    path("admin/", include(jobs_urls.admin_urlpatterns)),
    path("admin/", admin.site.urls),
    # --- dropped-in replacements for Keycloak -----------------------------
    path("", include(accounts_urls.oidc_urlpatterns)),
    # --- API documentation (the legacy Flask-RESTX UI lived at /docs/) -----
    path("api/schema/", SchemaView.as_view(), name="schema"),
    path("docs/", SwaggerView.as_view(), name="swagger-ui"),
    path("redoc/", RedocView.as_view(), name="redoc"),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

# Every error leaves the API in the legacy ``{"error": ...}`` envelope, including
# paths that match no route at all (see ``apps.core.views.not_found``).
handler404 = "apps.core.views.not_found"
handler500 = "apps.core.views.server_error"
