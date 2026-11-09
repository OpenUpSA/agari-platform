"""The Unfold admin is usable by a bootstrapped, non-superuser administrator.

``manage.py bootstrap_admin`` (and the Helm migrate Job) hands out a *staff*
account in the ``system-admin`` group, never a superuser, so nothing in the
admin may depend on ``is_superuser``. Django's admin gates changelists on the
per-model ``view_*``/``change_*`` permissions, which the registry does not carry,
so these tests pin the bridge between the two.
"""

from __future__ import annotations

import pytest
from django.contrib import admin
from django.contrib.auth.models import Group, Permission
from django.test import RequestFactory
from django.urls import reverse

from apps.accounts.models import User
from apps.activity.models import ActivityLog
from apps.core.permissions import PERMISSIONS
from apps.core.roles import SYSTEM_ADMIN_GROUP, admin_model_permission_ids
from apps.invites.models import Invitation
from apps.organisations.models import Organisation
from apps.pathogens.models import Pathogen
from apps.projects.models import Project
from apps.submissions.models import Submission

try:  # the queue is the one non-``apps.*`` admin an operator needs
    from django_tasks_db.models import DBTaskResult
except ImportError:  # pragma: no cover
    DBTaskResult = None

pytestmark = pytest.mark.django_db

_PLATFORM_MODELS = (
    User,
    Group,
    Organisation,
    Project,
    Pathogen,
    Submission,
    Invitation,
    ActivityLog,
)
#: The task queue is the only admin outside ``apps.*`` an operator needs.
ADMIN_MODELS = _PLATFORM_MODELS + ((DBTaskResult,) if DBTaskResult is not None else ())


def changelist(model) -> str:
    meta = model._meta
    return reverse(f"admin:{meta.app_label}_{meta.model_name}_changelist")


def test_a_system_admin_can_open_the_admin_and_every_changelist(client, system_admin):
    client.force_login(system_admin)
    admin_index = client.get(reverse("admin:index"))

    assert admin_index.status_code == 200
    app_list = admin_index.context["app_list"]
    assert {entry["app_label"] for entry in app_list} >= {
        "accounts",
        "core",
        "organisations",
        "projects",
        "pathogens",
        "submissions",
    }

    for model in ADMIN_MODELS:
        response = client.get(changelist(model))
        assert response.status_code == 200, f"{model.__name__} changelist is not reachable"


def test_a_system_admin_can_open_a_change_form(client, system_admin, plain_user):
    client.force_login(system_admin)
    url = reverse("admin:accounts_user_change", args=[plain_user.pk])

    assert client.get(url).status_code == 200


@pytest.mark.parametrize("fixture", ["plain_user", "organisation", "project", "pathogen"])
def test_a_system_admin_can_open_every_change_form(client, system_admin, request, fixture):
    obj = request.getfixturevalue(fixture)
    meta = obj._meta
    client.force_login(system_admin)

    response = client.get(
        reverse(f"admin:{meta.app_label}_{meta.model_name}_change", args=[obj.pk])
    )

    assert response.status_code == 200, meta.label


def test_every_registered_admin_form_can_be_built():
    """Django's ``check`` never validates ``fieldsets``, so a typo only explodes
    on the first HTTP request. Build every form instead - with an instance, since
    ``BaseUserAdmin`` swaps in ``add_fieldsets`` when ``obj is None``."""
    request = RequestFactory().get("/admin/")
    request.user = User(is_superuser=True, is_staff=True)

    for model, model_admin in admin.site._registry.items():
        label = model._meta.label
        for change, obj in ((False, None), (True, model())):
            try:
                model_admin.get_form(request, obj=obj, change=change)
            except Exception as exc:  # pragma: no cover - the assertion is the point
                raise AssertionError(f"{label}: admin form does not build ({exc})") from exc

        for inline in model_admin.get_inline_instances(request):
            try:
                inline.get_formset(request, obj=model())
            except Exception as exc:  # pragma: no cover
                raise AssertionError(
                    f"{label}: inline {inline.__name__} is broken ({exc})"
                ) from exc


def test_the_registry_codenames_still_work_alongside_the_model_permissions(system_admin):
    assert system_admin.is_superuser is False
    assert system_admin.has_perm("core.system_admin_access")
    assert system_admin.has_perm("accounts.change_user")
    assert system_admin.has_perm("auth.change_group")


def test_scoped_roles_do_not_gain_model_permissions(roles_synced):
    """Only the catch-all role may touch the admin's model permissions."""
    registry_ids = set(
        Permission.objects.filter(
            content_type__app_label="core", codename__in=PERMISSIONS
        ).values_list("id", flat=True)
    )
    bridge_ids = admin_model_permission_ids() - registry_ids
    scoped = Group.objects.exclude(name=SYSTEM_ADMIN_GROUP)
    leaked = {
        group.name: sorted(
            group.permissions.filter(id__in=bridge_ids).values_list("codename", flat=True)
        )
        for group in scoped
        if group.permissions.filter(id__in=bridge_ids).exists()
    }

    assert bridge_ids
    assert leaked == {}


def test_a_staff_user_without_the_group_is_still_denied(client, plain_user):
    """Staffing alone is not authorisation: the group is what grants access."""
    plain_user.is_staff = True
    plain_user.save(update_fields=["is_staff"])
    client.force_login(plain_user)

    assert client.get(reverse("admin:accounts_user_changelist")).status_code == 403


def test_a_non_staff_system_admin_is_redirected_to_the_login_page(client, system_admin):
    system_admin.is_staff = False
    system_admin.save(update_fields=["is_staff"])
    client.force_login(system_admin)

    response = client.get(reverse("admin:index"))

    assert response.status_code == 302
    assert reverse("admin:login") in response["Location"]
