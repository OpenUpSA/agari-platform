"""Seed local test data: organisations, one user per role, a project per schema.

Optional by construction: nothing in the deploy path calls this. ``agari-stack``
runs it from ``scripts/seed.sh`` when you ask for test data; production has no
reason to (and this command refuses to run outside ``DEBUG`` unless forced).

What it creates, all idempotently (re-running is safe):

* two organisations - NICD (RSA) and KEMRI - each with its own holder for
  every org-scoped role; the email says which is which
  (``nicd-org-owner@agari.localhost``, ``kemri-org-viewer@agari.localhost``);
* one account for each global role (``system-admin@agari.localhost``,
  ``agari-service-account@agari.localhost``) and each project role
  (``attr-project-admin@agari.localhost``, ...), signed in by magic link or
  the password below;
* one pathogen + schema per ``*.json`` in ``--schemas-dir`` (the reference
  schemas kept in ``agari-stack/schemas/``), and one public project per
  pathogen, split across the two organisations.

Users are created with ``accepted_terms=True`` so the SPA drops them straight
onto ``/projects`` instead of the terms screen. ``sync_roles`` runs first so
the global-role groups exist to add people to.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import transaction

from apps.core.enums import OrgRole, Privacy, ProjectRole
from apps.core.roles import ROLE_CATALOGUE, sync_roles
from apps.organisations.models import Organisation
from apps.organisations.services import add_org_member
from apps.pathogens.models import Pathogen, Schema
from apps.projects.models import Project, ProjectMembership

__all__ = ["Command"]

DEFAULT_PASSWORD_ENV = "AGARI_SEED_PASSWORD"
DEFAULT_PASSWORD = "agari-seed"

#: ``{schema file stem: (pathogen name, scientific name)}`` - the names double
#: as the SPA's ``getPathogenTypeFromId`` keys, so keep them matching.
PATHOGENS: dict[str, tuple[str, str]] = {
    "cholera": ("Cholera", "Vibrio cholerae"),
    "ecoli": ("Escherichia coli", "Escherichia coli"),
    "klebsiella": ("Klebsiella pneumoniae", "Klebsiella pneumoniae"),
    "malariaHuman": ("Malaria (human)", "Plasmodium falciparum"),
    "malariaVector": ("Malaria (vector)", "Anopheles gambiae"),
    "mpox": ("Mpox", "Monkeypox virus"),
    "sarscov": ("COVID-19", "Severe acute respiratory syndrome coronavirus 2"),
}

#: ``{key: (name, abbreviation, url)}`` - seeded in this order, projects are
#: dealt out round-robin across them.
ORGANISATIONS: list[tuple[str, str, str]] = [
    (
        "National Institute for Communicable Diseases - RSA",
        "NICD",
        "https://www.nicd.ac.za",
    ),
    ("Kenya Medical Research Institute", "KEMRI", "https://www.kemri.org"),
]

DESCRIPTION = "Seeded by `manage.py seed_dev_data` for local role testing."

#: Global roles are single accounts; they have no organisation to scope to.
GLOBAL_ROLES: tuple[str, ...] = ("system-admin", "agari-service-account")

#: Org roles are seeded once per organisation - see ``org_user_email``.
ORG_ROLES: tuple[tuple[str, OrgRole], ...] = (
    ("agari-org-owner", OrgRole.OWNER),
    ("agari-org-admin", OrgRole.ADMIN),
    ("agari-org-contributor", OrgRole.CONTRIBUTOR),
    ("agari-org-viewer", OrgRole.VIEWER),
)

#: Project roles are single accounts again: projects are dealt across both
#: organisations, so a per-org split would buy nothing.
PROJECT_ROLES: tuple[tuple[str, ProjectRole], ...] = (
    ("attr-project-admin", ProjectRole.ADMIN),
    ("attr-project-contributor", ProjectRole.CONTRIBUTOR),
    ("attr-project-viewer", ProjectRole.VIEWER),
)


def org_user_email(abbreviation: str, role_key: str) -> str:
    """``nicd-org-owner@agari.localhost`` - organisation abbreviation plus the
    role key without its ``agari-`` namespace prefix, so the address reads as
    "which org, which role" at a glance."""
    return f"{abbreviation.lower()}-{role_key.removeprefix('agari-')}@agari.localhost"


class Command(BaseCommand):
    help = (
        "Create optional local test data: two organisations with a user per "
        "role in each, and a project per schema in --schemas-dir. Idempotent; "
        "refuses to run in production settings without --force."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--schemas-dir",
            default=os.environ.get("AGARI_SEED_SCHEMAS_DIR", ""),
            help=(
                "Directory of per-pathogen JSON schemas (agari-stack/schemas). "
                "Empty skips pathogens and projects. Defaults to "
                "AGARI_SEED_SCHEMAS_DIR."
            ),
        )
        parser.add_argument(
            "--password-env",
            default=DEFAULT_PASSWORD_ENV,
            help=(
                "Environment variable holding the password for every seeded "
                f"user. Defaults to {DEFAULT_PASSWORD_ENV} (falls back to "
                f"'{DEFAULT_PASSWORD}')."
            ),
        )
        parser.add_argument(
            "--force",
            action="store_true",
            help="Run even when DEBUG is off (never needed on a real deployment).",
        )

    def handle(self, *args, **options) -> None:
        if not settings.DEBUG and not options["force"]:
            raise CommandError(
                "Refusing to seed test data outside DEBUG. This is a local "
                "development fixture, not a deployment step (use --force to "
                "override)."
            )

        # Groups for the global roles have to exist before anyone joins them.
        sync_roles()

        password = os.environ.get(options["password_env"]) or DEFAULT_PASSWORD
        schemas_dir = Path(options["schemas_dir"]) if options["schemas_dir"] else None

        with transaction.atomic():
            orgs = self._seed_organisations()
            users = self._seed_users(password)
            self._seed_memberships(orgs, users)
            if schemas_dir is not None:
                self._seed_projects(schemas_dir, orgs, users)

        user_count = len(GLOBAL_ROLES) + len(ORG_ROLES) * len(ORGANISATIONS) + len(PROJECT_ROLES)
        self.stdout.write(
            self.style.SUCCESS(
                f"Seeded {len(ORGANISATIONS)} organisations, {user_count} users "
                f"(password: ${options['password_env']} or '{DEFAULT_PASSWORD}')."
            )
        )

    # -- organisations ------------------------------------------------------

    def _seed_organisations(self) -> list[Organisation]:
        orgs: list[Organisation] = []
        for name, abbreviation, url in ORGANISATIONS:
            org, created = Organisation.objects.get_or_create(
                name=name,
                defaults={"abbreviation": abbreviation, "url": url, "about": DESCRIPTION},
            )
            if created:
                self.stdout.write(f"  organisation: {name}")
            orgs.append(org)
        return orgs

    # -- users --------------------------------------------------------------

    def _seed_users(self, password: str) -> dict[str, Any]:
        """``{"global": {key: user}, "org": [{key: user}, ...], "project": {...}}``.

        The ``org`` list is parallel to :data:`ORGANISATIONS`, so callers pair
        it up with ``zip(orgs, users["org"])``.
        """
        User = get_user_model()  # noqa: N806
        users: dict[str, Any] = {"global": {}, "org": [], "project": {}}

        def make(email: str, role_key: str) -> Any:
            user, created = User.objects.get_or_create(
                email=email,
                defaults={
                    "username": email,
                    "name": ROLE_CATALOGUE[role_key].name,
                    "surname": "Seed",
                    "accepted_terms": True,
                    "accepted_governance": True,
                },
            )
            if created:
                # Always a usable password: the point of these accounts is that
                # a script can sign in as each role.
                user.set_password(password)
                user.save(update_fields=["password"])
                self.stdout.write(f"  user: {email}")
            return user

        for key in GLOBAL_ROLES:
            users["global"][key] = make(f"{key}@agari.localhost", key)
        for _, abbreviation, _ in ORGANISATIONS:
            users["org"].append(
                {key: make(org_user_email(abbreviation, key), key) for key, _ in ORG_ROLES}
            )
        for key, _ in PROJECT_ROLES:
            users["project"][key] = make(f"{key}@agari.localhost", key)
        return users

    # -- memberships --------------------------------------------------------

    def _seed_memberships(self, orgs: list[Organisation], users: dict[str, Any]) -> None:
        # Global roles travel as Django groups; org/project roles as membership
        # rows (see apps/core/rbac.py).
        for key in GLOBAL_ROLES:
            users["global"][key].groups.add(Group.objects.get(name=key))

        # Every organisation gets its own holder for every org role, so the
        # same role can be compared across NICD and KEMRI.
        for org, org_users in zip(orgs, users["org"], strict=False):
            for key, org_role in ORG_ROLES:
                add_org_member(org, org_users[key], org_role)

    # -- pathogens, schemas, projects ---------------------------------------

    def _seed_projects(
        self, schemas_dir: Path, orgs: list[Organisation], users: dict[str, Any]
    ) -> None:
        project_roles = dict(PROJECT_ROLES)
        dealt = 0
        for stem, (name, scientific_name) in PATHOGENS.items():
            schema_file = schemas_dir / f"{stem}.json"
            if not schema_file.is_file():
                raise CommandError(f"{schema_file} not found in {schemas_dir}")

            pathogen, created = Pathogen.objects.get_or_create(
                name=name,
                defaults={
                    "scientific_name": scientific_name,
                    "description": DESCRIPTION,
                },
            )
            if created:
                self.stdout.write(f"  pathogen: {name}")
            schema, _ = Schema.objects.get_or_create(
                pathogen=pathogen,
                name=stem,
                defaults={
                    "schema": json.loads(schema_file.read_text()),
                    "description": DESCRIPTION,
                },
            )
            if pathogen.schema_id is None:
                pathogen.schema = schema
                pathogen.save(update_fields=["schema"])

            project, created = Project.objects.get_or_create(
                name=f"{name} reference project",
                organisation=orgs[dealt % len(orgs)],
                defaults={
                    "description": DESCRIPTION,
                    "pathogen": pathogen,
                    # The creator is the owner of whichever org the project
                    # lands in, which is what POST /projects/ would do.
                    "user": users["org"][dealt % len(orgs)]["agari-org-owner"],
                    "privacy": Privacy.PUBLIC,
                },
            )
            if created:
                self.stdout.write(
                    f"  project: {project.name} @ {project.organisation.abbreviation}"
                )
            for key, role in project_roles.items():
                ProjectMembership.objects.get_or_create(
                    user=users["project"][key], project=project, defaults={"role": role}
                )
            dealt += 1
