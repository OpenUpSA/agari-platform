"""Seed local test data: organisations, one user per role, a project per schema.

Optional by construction: nothing in the deploy path calls this. ``agari-stack``
runs it from ``scripts/seed.sh`` when you ask for test data; production has no
reason to (and this command refuses to run outside ``DEBUG`` unless forced).

What it creates, all idempotently (re-running is safe):

* two organisations - NICD (RSA) and KEMRI - with an ``org-owner`` member each;
* one user per role key in the permission registry (``system-admin``,
  ``agari-org-owner``, ``attr-project-viewer``, ...), email
  ``<role>@agari.localhost``, signed in by magic link or the password below;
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


class Command(BaseCommand):
    help = (
        "Create optional local test data: two organisations, one user per role, "
        "and a project per schema in --schemas-dir. Idempotent; refuses to run "
        "in production settings without --force."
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

        self.stdout.write(
            self.style.SUCCESS(
                f"Seeded {len(ORGANISATIONS)} organisations, {len(ROLE_CATALOGUE)} "
                f"role users (password: ${options['password_env']} or '{DEFAULT_PASSWORD}')."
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

    def _seed_users(self, password: str) -> dict[str, object]:
        User = get_user_model()  # noqa: N806
        users: dict[str, object] = {}
        for key in ROLE_CATALOGUE:
            email = f"{key}@agari.localhost"
            user, created = User.objects.get_or_create(
                email=email,
                defaults={
                    "username": email,
                    "name": ROLE_CATALOGUE[key].name,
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
            users[key] = user
        return users

    # -- memberships --------------------------------------------------------

    def _seed_memberships(self, orgs: list[Organisation], users: dict[str, object]) -> None:
        # Global roles travel as Django groups; org/project roles as membership
        # rows (see apps/core/rbac.py).
        for key in ("system-admin", "agari-service-account"):
            users[key].groups.add(Group.objects.get(name=key))

        # Every org role in the first organisation; its owner also owns the
        # second one so KEMRI is manageable with the same account.
        for key, org_role in (
            ("agari-org-owner", OrgRole.OWNER),
            ("agari-org-admin", OrgRole.ADMIN),
            ("agari-org-contributor", OrgRole.CONTRIBUTOR),
            ("agari-org-viewer", OrgRole.VIEWER),
        ):
            add_org_member(orgs[0], users[key], org_role)
        add_org_member(orgs[1], users["agari-org-owner"], OrgRole.OWNER)

    # -- pathogens, schemas, projects ---------------------------------------

    def _seed_projects(
        self, schemas_dir: Path, orgs: list[Organisation], users: dict[str, object]
    ) -> None:
        project_roles = {
            "attr-project-admin": ProjectRole.ADMIN,
            "attr-project-contributor": ProjectRole.CONTRIBUTOR,
            "attr-project-viewer": ProjectRole.VIEWER,
        }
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
                defaults={"schema": json.loads(schema_file.read_text()), "description": DESCRIPTION},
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
                    "user": users["agari-org-owner"],
                    "privacy": Privacy.PUBLIC,
                },
            )
            if created:
                self.stdout.write(f"  project: {project.name} @ {project.organisation.abbreviation}")
            for key, role in project_roles.items():
                ProjectMembership.objects.get_or_create(
                    user=users[key], project=project, defaults={"role": role}
                )
            dealt += 1
