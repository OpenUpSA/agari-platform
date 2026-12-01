"""``seed_dev_data``: the optional local test fixture.

The command is never called by the deploy path, so what matters is: every org
gets its own holder for every org role (with an email that says which is
which), two organisations, a project per schema, it is idempotent, and it
refuses to run against production settings.
"""

from __future__ import annotations

import json

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError

from apps.core.enums import OrgRole, ProjectRole
from apps.core.management.commands.seed_dev_data import org_user_email
from apps.organisations.models import Organisation, OrganisationMembership
from apps.pathogens.models import Pathogen, Schema
from apps.projects.models import Project, ProjectMembership

pytestmark = pytest.mark.django_db

User = get_user_model()


def run(*args: str, **kwargs) -> str:
    from io import StringIO

    # The suite runs with DEBUG=False, so the production guard needs override.
    args = (*args, "--force") if "--force" not in args else args
    out = StringIO()
    call_command("seed_dev_data", *args, stdout=out, stderr=out, **kwargs)
    return out.getvalue()


@pytest.fixture
def schemas_dir(tmp_path):
    """One tiny schema file per entry the command expects."""
    from apps.core.management.commands.seed_dev_data import PATHOGENS

    for stem in PATHOGENS:
        (tmp_path / f"{stem}.json").write_text(
            json.dumps({"type": "object", "properties": {"isolate_id": {"type": "string"}}})
        )
    return tmp_path


def test_it_creates_a_user_per_role_per_org(roles_synced):
    run()

    emails = {user.email for user in User.objects.all()}
    # Org roles: one holder per role in each organisation, address naming both.
    for abbreviation in ("NICD", "KEMRI"):
        for key in ("org-owner", "org-admin", "org-contributor", "org-viewer"):
            assert org_user_email(abbreviation, f"agari-{key}") in emails
    # Global and project roles: a single account each, bare role key.
    for key in (
        "system-admin",
        "agari-service-account",
        "attr-project-admin",
        "attr-project-contributor",
        "attr-project-viewer",
    ):
        assert f"{key}@agari.localhost" in emails
    # 4 org roles x 2 orgs + 2 global + 3 project.
    assert len(emails) == 8 + 2 + 3

    system_admin = User.objects.get(email="system-admin@agari.localhost")
    assert system_admin.accepted_terms
    assert system_admin.check_password("agari-seed")
    assert system_admin.has_perm("core.system_admin_access")


def test_it_seeds_both_organisations_with_their_own_owner(roles_synced):
    run()

    assert set(Organisation.objects.values_list("name", flat=True)) == {
        "National Institute for Communicable Diseases - RSA",
        "Kenya Medical Research Institute",
    }
    owners = {org.abbreviation: org.owner.email for org in Organisation.objects.all()}
    assert owners == {
        "NICD": "nicd-org-owner@agari.localhost",
        "KEMRI": "kemri-org-owner@agari.localhost",
    }


def test_org_roles_land_as_membership_rows_per_org(roles_synced):
    run()

    expected = {
        "agari-org-owner": OrgRole.OWNER,
        "agari-org-admin": OrgRole.ADMIN,
        "agari-org-contributor": OrgRole.CONTRIBUTOR,
        "agari-org-viewer": OrgRole.VIEWER,
    }
    for org in Organisation.objects.all():
        for key, org_role in expected.items():
            membership = OrganisationMembership.objects.get(
                user__email=org_user_email(org.abbreviation, key), organisation=org
            )
            assert membership.role == org_role
        # Nobody holds an org role in the *other* organisation: each account
        # is scoped to the org its address names.
        other = "KEMRI" if org.abbreviation == "NICD" else "NICD"
        assert not OrganisationMembership.objects.filter(
            user__email__startswith=f"{other.lower()}-",
            organisation=org,
        ).exists()


def test_it_creates_a_project_per_schema(roles_synced, schemas_dir):
    run("--schemas-dir", str(schemas_dir))

    assert Pathogen.objects.count() == len(list(schemas_dir.glob("*.json")))
    assert Schema.objects.count() == Pathogen.objects.count()
    assert Project.objects.count() == len(list(schemas_dir.glob("*.json")))
    # Dealt round-robin: both organisations own projects, every project has a
    # pathogen with a current schema, and all three project roles are members.
    assert set(Project.objects.values_list("organisation__abbreviation", flat=True)) == {
        "NICD",
        "KEMRI",
    }
    for project in Project.objects.select_related("pathogen"):
        assert project.pathogen.schema_id is not None
        assert set(project.memberships.values_list("role", flat=True)) == set(ProjectRole)


def test_running_it_twice_changes_nothing(roles_synced, schemas_dir):
    run("--schemas-dir", str(schemas_dir))

    def counts() -> dict[str, int]:
        return {
            "users": User.objects.count(),
            "orgs": Organisation.objects.count(),
            "projects": Project.objects.count(),
            "memberships": OrganisationMembership.objects.count()
            + ProjectMembership.objects.count(),
            "pathogens": Pathogen.objects.count(),
        }

    before = counts()
    run("--schemas-dir", str(schemas_dir))
    assert counts() == before


def test_it_refuses_to_run_outside_debug(roles_synced, settings):
    settings.DEBUG = False

    with pytest.raises(CommandError, match="Refusing to seed"):
        from io import StringIO

        call_command("seed_dev_data", stdout=StringIO())
