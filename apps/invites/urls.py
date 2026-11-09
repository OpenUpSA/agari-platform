"""URLs for ``/invites/...``.

Mounted under the API root by ``config/urls.py``.
"""

from __future__ import annotations

from django.urls import path

from .views import (
    EmailChangeConfirmView,
    LoginLinkAcceptView,
    OrganisationInviteAcceptView,
    OrganisationInviteDetailView,
    OrganisationInviteView,
    ProjectInviteAcceptView,
    ProjectInviteDetailView,
    ProjectInviteView,
)

app_name = "invites"

urlpatterns = [
    # Listing and revocation (authenticated, permission-checked).
    path("project/<uuid:project_id>", ProjectInviteView.as_view(), name="project-invites"),
    path(
        "project/<uuid:project_id>/<uuid:user_id>",
        ProjectInviteDetailView.as_view(),
        name="project-invite-detail",
    ),
    path("organisation/<uuid:org_id>", OrganisationInviteView.as_view(), name="org-invites"),
    path(
        "organisation/<uuid:org_id>/<uuid:user_id>",
        OrganisationInviteDetailView.as_view(),
        name="org-invite-detail",
    ),
    # Acceptance (public: the token is the authority).
    path(
        "project/<str:token>/accept",
        ProjectInviteAcceptView.as_view(),
        name="project-invite-accept",
    ),
    path(
        "organisation/<str:token>/accept",
        OrganisationInviteAcceptView.as_view(),
        name="org-invite-accept",
    ),
    path("email/<str:token>/confirm", EmailChangeConfirmView.as_view(), name="email-confirm"),
    path("login/<str:token>/accept", LoginLinkAcceptView.as_view(), name="login-link-accept"),
]
