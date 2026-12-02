"""Seed the UAT fixture set: the accounts, organisations and projects the
User Acceptance Testing guide names in section 2.

Companion to ``seed_dev_data``: that command seeds role-coverage data for
development; this one seeds the exact personas and fixtures the acceptance
suite (``tests/uat/``) logs in as. Same rules: idempotent, refuses to run
outside ``DEBUG`` unless ``--force``, never called by the deploy path.

Accounts (all ``@agari.localhost``, password via ``AGARI_SEED_PASSWORD``):

================  =========================================================
TE-OWNER         organisation owner (full control)
TE-ORGA          organisation admin (cannot change the owner)
TE-ORGC          organisation contributor (org-wide submit)
TE-ORGV          organisation viewer (org-wide read-only)
TE-PADM          project admin on Project A only (org-partial elsewhere)
TE-C1            contributor on Projects A and B (org-partial)
TE-C2            contributor on Project A only (org-partial; unassigned on B)
TE-VIEW          viewer on Projects A and B (org-partial)
TE-NONE          active account, no project role
TE-DIS           disabled account (``is_active=False``)
TE-XORG          owner of the second organisation
TE-INV           NOT created — the guide wants a fresh invitee mailbox
================  =========================================================

Org-partial is the role for project-scoped collaborators: it grants nothing
(``Role.from_org_role`` maps it to None) but makes them members of the org so
``visible_projects`` shows them the org's private Project A.

Steps: 1a accounts + orgs, 1b projects + memberships, 1c
submissions/isolates/files + search indexing (all in this file).
"""

from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import transaction

from apps.core.enums import FileType, IsolateStatus, OrgRole, Privacy, ProjectRole, SubmissionStatus
from apps.core.roles import sync_roles
from apps.organisations.models import Organisation
from apps.organisations.services import add_org_member
from apps.pathogens.system_seed import PACKAGED_SCHEMAS_DIR, PATHOGENS, load_pathogens
from apps.projects.models import Project, ProjectMembership
from apps.search.tasks import index_isolates_now
from apps.storage import s3
from apps.submissions.models import Isolate, Submission, SubmissionFile

__all__ = ["Command"]

DEFAULT_PASSWORD_ENV = "AGARI_SEED_PASSWORD"
DEFAULT_PASSWORD = "agari-seed"

DESCRIPTION = "Seeded by `manage.py seed_uat_data` for the UAT run."

#: ``{key: (name, surname, org role in the test org)}`` — the guide's account
#: table. ``None`` org role = not a member of the test org. TE-INV is absent
#: on purpose: AUTH-02 invites a fresh address during the run.
UAT_ACCOUNTS: dict[str, tuple[str, str, OrgRole | None]] = {
    "te-owner": ("UAT", "Owner", OrgRole.OWNER),
    "te-orga": ("UAT", "Org Admin", OrgRole.ADMIN),
    "te-orgc": ("UAT", "Org Contributor", OrgRole.CONTRIBUTOR),
    "te-orgv": ("UAT", "Org Viewer", OrgRole.VIEWER),
    "te-padm": ("UAT", "Project Admin", OrgRole.PARTIAL),
    "te-c1": ("UAT", "Contributor One", OrgRole.PARTIAL),
    "te-c2": ("UAT", "Contributor Two", OrgRole.PARTIAL),
    "te-view": ("UAT", "Project Viewer", OrgRole.PARTIAL),
    "te-none": ("UAT", "No Project", None),  # T2: no org row → no private access
    "te-dis": ("UAT", "Disabled", OrgRole.PARTIAL),
    # te-xorg lives in the second org only; te-inv is never created here.
}

#: The disabled persona — created active-looking except for ``is_active``.
DISABLED_KEY = "te-dis"

#: Two organisations: the test org the guide's mapping table refers to, and a
#: second one so TE-XORG is genuinely cross-organisation.
ORG_NAMES: tuple[tuple[str, str], ...] = (
    ("UAT Test Organisation", "UAT"),
    ("UAT Cross Organisation", "UATX"),
)

#: ``{project name: (fixture code, privacy, pathogen stem)}`` — the guide's
#: three project fixtures plus Project C, the ecoli pathogen fixture added
#: for E. coli dashboard coverage, and D/E/F which close the gap: every
#: pathogen the platform ships now has a UAT project with published samples.
#: Pathogens differ per project so PROJ-02's
#: search-by-pathogen has something to distinguish; mpox carries
#: ``lineage_clade_name`` for the dashboard lineage facet (cholera/ecoli do
#: not — they only carry ``lineage_name``).
UAT_PROJECTS: dict[str, tuple[str, Privacy, str]] = {
    "Project A": ("P-PRIV", Privacy.PRIVATE, "cholera"),
    "Project B": ("P-SEMI", Privacy.SEMI_PRIVATE, "mpox"),
    "Project C": ("P-EC", Privacy.SEMI_PRIVATE, "ecoli"),
    "Public Project": ("P-PUB", Privacy.PUBLIC, "sarscov"),
    # Semi-private like B/C: the suite's visibility assertions only ever name
    # A/B/C/Public, so extra projects change no count it pins.
    "Project D": ("P-KLEB", Privacy.SEMI_PRIVATE, "klebsiella"),
    "Project E": ("P-MALH", Privacy.SEMI_PRIVATE, "malariaHuman"),
    "Project F": ("P-MALV", Privacy.SEMI_PRIVATE, "malariaVector"),
}

#: ``{project name: {account key: project role}}`` — the guide's
#: project-and-account mapping table. TE-C2 is deliberately absent from
#: Project B (the unassigned same-org account for RBAC-06) and the public
#: project has no members at all (TE-NONE/TE-XORG check plain visibility).
UAT_MEMBERSHIPS: dict[str, dict[str, ProjectRole]] = {
    "Project A": {
        "te-padm": ProjectRole.ADMIN,
        "te-c1": ProjectRole.CONTRIBUTOR,
        "te-c2": ProjectRole.CONTRIBUTOR,
        "te-view": ProjectRole.VIEWER,
    },
    "Project B": {
        "te-c1": ProjectRole.CONTRIBUTOR,
        "te-view": ProjectRole.VIEWER,
    },
    # Mirrors B — TE-C2 stays absent here too.
    "Project C": {
        "te-c1": ProjectRole.CONTRIBUTOR,
        "te-view": ProjectRole.VIEWER,
    },
    "Project D": {
        "te-c1": ProjectRole.CONTRIBUTOR,
        "te-view": ProjectRole.VIEWER,
    },
    "Project E": {
        "te-c1": ProjectRole.CONTRIBUTOR,
        "te-view": ProjectRole.VIEWER,
    },
    "Project F": {
        "te-c1": ProjectRole.CONTRIBUTOR,
        "te-view": ProjectRole.VIEWER,
    },
    "Public Project": {},
}

#: ``(country, province)`` pairs cycled through every submission's isolates:
#: two countries × two regions each, so the dashboard (DASH-01/02) has
#: cross-geography aggregates and the DATA suite has filter material.
GEO_SPOTS: tuple[tuple[str, str], ...] = (
    ("South Africa", "Western Cape"),
    ("South Africa", "Gauteng"),
    ("Kenya", "Nairobi"),
    ("Kenya", "Mombasa"),
)

#: Days-ago offsets cycling through the isolate list: spreads collection
#: dates across ~12 months (including the current month — offset 5) so the
#: dashboard's "Previous 12 Months" and Monthly controls always have data.
#: Re-seeding recomputes the dates, so the window never goes stale.
DATE_OFFSETS: tuple[int, ...] = (
    5,
    40,
    75,
    110,
    145,
    180,
    215,
    250,
    285,
    320,
    355,
    20,
    55,
    90,
    125,
    160,
)

#: ``{pathogen stem: lineage values}`` — schema-valid free strings, one
#: entry per stem whose schema HAS a lineage field: cholera/ecoli carry
#: ``lineage_name`` (ecoli's values are phylogroups), mpox/sarscov/malaria*
#: ``lineage_clade_name``, which is what the dashboard's lineage facet reads.
#: klebsiella has no lineage field at all — its typing fields are K/O/ST,
#: seeded through FIXTURE_FIELDS.
LINEAGES: dict[str, tuple[str, ...]] = {
    "cholera": ("O1 El Tor", "O1 Classical", "O139"),
    "ecoli": ("B2", "B1", "A"),
    "mpox": ("Clade I", "Clade II", "Clade IIb"),
    "sarscov": ("BA.2", "BA.5", "XBB.1.5"),
    "malariaHuman": ("3D7", "HB3", "Dd2"),
    "malariaVector": ("Gambiae", "Arabiensis", "Coluzzii"),
}

#: ``{stem: lineage property name}`` — which of the two lineage fields the
#: stem's schema defines.
LINEAGE_FIELD: dict[str, str] = {
    "cholera": "lineage_name",
    "ecoli": "lineage_name",
    "mpox": "lineage_clade_name",
    "sarscov": "lineage_clade_name",
    "malariaHuman": "lineage_clade_name",
    "malariaVector": "lineage_clade_name",
}

#: ``{stem: {field: fixture value}}`` — the values the acceptance suite pins
#: (see test_seed_uat_data) plus the typing fields the map filters read. A
#: tuple cycles by isolate number; ``{isolate_id}`` is formatted per isolate.
#: A field the schema doesn't define is dropped (all seven schemas are
#: ``additionalProperties: false``), and an enum miss falls back to the row's
#: enum pick — a fixture value must never make a row invalid.
FIXTURE_FIELDS: dict[str, dict[str, Any]] = {
    "cholera": {
        "study_id": "UAT-STUDY",
        "specimen_source_material_category": "Human Clinical Specimen",
        "biospecimen": "Stool",
        # The Map Display options cholera offers (sequence_type, serogroup,
        # serotype, biotype) — free strings in cholera.json. Without these the
        # map tab had no field with data and rendered zeros next to a populated
        # isolates table.
        "sequence_type": ("ST-141", "ST-37", "ST-614"),
        "serogroup": ("O1", "O139"),
        "serotype": ("O1 Ogawa", "O1 Inaba", "O139"),
        "biotype": ("El Tor", "Classical"),
    },
    "ecoli": {
        "study_id": "UAT-STUDY",
        "fasta_file_name": "{isolate_id}.fasta",
        "specimen_source_material_category": "Human Clinical",
        "biospecimen": "Feces/Stool",
        "organism": "Escherichia coli",
        "purpose_of_sampling": "Non-Targeted: Surveillance",
        "host_scientific_name": "Homo Sapiens",
        "O_type": ("O157", "O26", "O103"),
        "serotype": ("O157:H7", "O26:H11", "O103:H2"),
        "sequence_type": ("ST131", "ST11", "ST10"),
    },
    "mpox": {
        "purpose_of_sampling": "Surveillance",
        "organism": "Mpox virus",
    },
    "sarscov": {
        "organism": "Severe Acute Respiratory Syndrome Coronavirus 2",
        "host_scientific_name": "Homo Sapiens",
    },
    "klebsiella": {
        "study_id": "UAT-STUDY",
        "fasta_file_name": "{isolate_id}.fasta",
        "specimen_source_material_category": "Human Clinical",
        "biospecimen": "Blood",
        "organism": "Klebsiella pneumoniae",
        "host_scientific_name": "Homo Sapiens",
        "K_type": ("K1", "K2", "K57"),
        "O_type": ("O1", "O2", "O3"),
        "sequence_type": ("ST15", "ST147", "ST23"),
    },
    "malariaHuman": {
        "organism": "Plasmodium Falciparum",
        "host_scientific_name": "Homo Sapiens",
        "host_disease": "Malaria",
        "sequencing_instrument": "Illumina",
    },
    "malariaVector": {
        "second_host_scientific_name": "Anopheles Gambiae",
        "sequencing_instrument": "Illumina",
    },
}

#: ``{pathogen stem: {country: sample_collected_by}}`` — pinned collector
#: enums for the stems that ask for one and the acceptance suite asserts on
#: (mpox, sarscov); malaria* has no pinned value, its required-fill picks a
#: country-tagged enum itself. GEO_SPOTS only yields South Africa/Kenya —
#: both keys exist per stem.
COLLECTORS: dict[str, dict[str, str]] = {
    "mpox": {
        "South Africa": "National Institute for Communicable Diseases (Parasitology Reference Unit) (South Africa)",
        "Kenya": "Kenya Medical Research Institute (KEMRI) network (Kenya)",
    },
    "sarscov": {
        "South Africa": "National Institute For Communicable Diseases (Parasitology Reference Unit) (South Africa)",
        "Kenya": "Kenya Medical Research Institute (Kemri) Network (Kenya)",
    },
}

#: ``{project name: [submission fixture, …]}`` — the guide's data fixtures.
#: A gets P-PRIV's "one published sample and one draft" (the draft is
#: te-c1's, so RBAC-03's Project Admin can publish it and RBAC-01's other
#: contributor must not see it); B carries P-SEMI's dashboard aggregates;
#: the public project carries bulk published data for the DATA suite (P-PUB).
UAT_SUBMISSIONS: dict[str, list[dict[str, Any]]] = {
    "Project A": [
        {
            "name": "UAT-A published",
            "prefix": "UAT-A-PUB",
            "owner": "te-c1",
            "status": SubmissionStatus.PUBLISHED,
            "isolates": 2,
        },
        {
            "name": "UAT-A draft",
            "prefix": "UAT-A-DRF",
            "owner": "te-c1",
            "status": SubmissionStatus.DRAFT,
            "isolates": 2,
        },
    ],
    "Project B": [
        {
            "name": "UAT-B published",
            "prefix": "UAT-B",
            "owner": "te-c1",
            "status": SubmissionStatus.PUBLISHED,
            "isolates": 12,
        },
    ],
    "Project C": [
        {
            "name": "UAT-C published",
            "prefix": "UAT-C",
            "owner": "te-c1",
            "status": SubmissionStatus.PUBLISHED,
            "isolates": 8,
        },
    ],
    "Public Project": [
        {
            "name": "UAT-PUBLIC published",
            "prefix": "UAT-P",
            "owner": "te-owner",
            "status": SubmissionStatus.PUBLISHED,
            "isolates": 16,
        },
    ],
    "Project D": [
        {
            "name": "UAT-D published",
            "prefix": "UAT-D",
            "owner": "te-c1",
            "status": SubmissionStatus.PUBLISHED,
            "isolates": 8,
        },
    ],
    "Project E": [
        {
            "name": "UAT-E published",
            "prefix": "UAT-E",
            "owner": "te-c1",
            "status": SubmissionStatus.PUBLISHED,
            "isolates": 8,
        },
    ],
    "Project F": [
        {
            "name": "UAT-F published",
            "prefix": "UAT-F",
            "owner": "te-c1",
            "status": SubmissionStatus.PUBLISHED,
            "isolates": 8,
        },
    ],
}


def uat_email(key: str) -> str:
    """``te-owner@agari.localhost`` — the guide's account ID as an address."""
    return f"{key}@agari.localhost"


class Command(BaseCommand):
    help = (
        "Create the UAT fixture accounts, organisations and projects from "
        "the User Acceptance Testing guide. Idempotent; refuses to run in "
        "production settings without --force."
    )

    def add_arguments(self, parser: CommandParser) -> None:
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
            "--schemas-dir",
            default=os.environ.get("AGARI_SEED_SCHEMAS_DIR", "")
            or str(PACKAGED_SCHEMAS_DIR),
            help=(
                "Directory of per-pathogen JSON schemas — required, the UAT "
                "projects are built on them. Defaults to "
                "AGARI_SEED_SCHEMAS_DIR, else the schemas shipped with the "
                "image (agari-platform/schemas)."
            ),
        )
        parser.add_argument(
            "--force",
            action="store_true",
            help="Run even when DEBUG is off (never needed on a real deployment).",
        )
        parser.add_argument(
            "--delete",
            action="store_true",
            help=(
                "Unseed: remove everything this command creates (UAT accounts, "
                "organisations, fixture projects/submissions + their search "
                "documents) and sweep run leftovers (UAT PROJ*/UAT SUBM*). "
                "Pathogens, schemas and global role groups are left alone — "
                "they are shared with seed_dev_data."
            ),
        )

    def handle(self, *args: Any, **options: Any) -> None:
        if not settings.DEBUG and not options["force"]:
            raise CommandError(
                "Refusing to seed UAT data outside DEBUG. This is a local "
                "test fixture, not a deployment step (use --force to override)."
            )

        if options["delete"]:
            self._delete()
            return

        # Groups for the global roles have to exist before anyone joins them.
        sync_roles()

        password = os.environ.get(options["password_env"]) or DEFAULT_PASSWORD
        raw_schemas_dir = options["schemas_dir"]
        if not raw_schemas_dir:
            raise CommandError(
                "No --schemas-dir given (the UAT projects need their "
                "pathogen schemas, e.g. agari-stack/schemas). Pass "
                "--schemas-dir or set AGARI_SEED_SCHEMAS_DIR."
            )
        schemas_dir = Path(raw_schemas_dir)
        if not schemas_dir.is_dir():
            raise CommandError(
                f"--schemas-dir {schemas_dir} is not a directory (the UAT "
                "projects need their pathogen schemas, e.g. agari-stack/schemas)."
            )

        with transaction.atomic():
            orgs = self._seed_organisations()
            users = self._seed_users(password, orgs)
            # System reference data first: every pathogen + schema, with this
            # run's JSON — the same loader seed_dev_data and
            # `manage.py load_system` use, so no run can leave a stale schema.
            pathogens = load_pathogens(
                schemas_dir, description=DESCRIPTION, out=self.stdout.write
            )
            projects = self._seed_projects(pathogens, orgs, users)
            isolate_ids = self._seed_submissions(projects, users)

        self._index_search(isolate_ids)

        self.stdout.write(
            self.style.SUCCESS(
                f"Seeded {len(ORG_NAMES)} organisations, {len(users)} UAT "
                f"accounts, {len(projects)} projects and {len(isolate_ids)} "
                f"isolates (password: ${options['password_env']} or "
                f"'{DEFAULT_PASSWORD}')."
            )
        )
        self.stdout.write(
            "  note: te-inv@agari.localhost is NOT created — invite it during AUTH-02"
        )

    # -- organisations ------------------------------------------------------

    def _seed_organisations(self) -> dict[str, Organisation]:
        orgs: dict[str, Organisation] = {}
        for name, abbreviation in ORG_NAMES:
            org, created = Organisation.objects.get_or_create(
                name=name,
                defaults={
                    "abbreviation": abbreviation,
                    "url": "https://agari.localhost",
                    "about": DESCRIPTION,
                },
            )
            if created:
                self.stdout.write(f"  organisation: {name}")
            orgs[abbreviation] = org
        return orgs

    # -- users --------------------------------------------------------------

    def _seed_users(self, password: str, orgs: dict[str, Organisation]) -> dict[str, Any]:
        """``{key: user}`` for every persona; org memberships follow their role.

        Re-seeding also *repairs* accounts a previous run disabled (RBAC-07
        disables one mid-session), so a fresh seed is a fresh starting state —
        except TE-DIS, which is always disabled.
        """
        User = get_user_model()  # noqa: N806
        test_org = orgs["UAT"]
        cross_org = orgs["UATX"]
        users: dict[str, Any] = {}

        for key, (name, surname, org_role) in UAT_ACCOUNTS.items():
            email = uat_email(key)
            user, created = User.objects.get_or_create(
                email=email,
                defaults={
                    "username": email,
                    "name": name,
                    "surname": surname,
                    "accepted_terms": True,
                    "accepted_governance": True,
                },
            )
            if created:
                user.set_password(password)
                user.save(update_fields=["password"])
                self.stdout.write(f"  user: {email}")
            should_be_active = key != DISABLED_KEY
            if user.is_active != should_be_active:
                user.is_active = should_be_active
                user.save(update_fields=["is_active"])
            if org_role is not None:
                add_org_member(test_org, user, org_role)
            users[key] = user

        # TE-XORG owns the second organisation (cross-org checks in RBAC-06).
        xorg, created = User.objects.get_or_create(
            email=uat_email("te-xorg"),
            defaults={
                "username": uat_email("te-xorg"),
                "name": "UAT",
                "surname": "Cross Org",
                "accepted_terms": True,
                "accepted_governance": True,
            },
        )
        if created:
            xorg.set_password(password)
            xorg.save(update_fields=["password"])
            self.stdout.write(f"  user: {uat_email('te-xorg')}")
        add_org_member(cross_org, xorg, OrgRole.OWNER)
        users["te-xorg"] = xorg
        return users

    # -- projects -----------------------------------------------------------

    def _seed_projects(
        self,
        pathogens: dict[str, Any],
        orgs: dict[str, Organisation],
        users: dict[str, Any],
    ) -> dict[str, Project]:
        """The guide's fixtures: A private, B semi-private, public, plus D/E/F
        for the pathogens the guide never named.

        Memberships follow the mapping table — TE-C2 absent from Project B,
        the public project memberless. Re-seeding resets privacy and roles a
        previous run may have edited.
        """
        projects: dict[str, Project] = {}
        for name, (fixture, privacy, stem) in UAT_PROJECTS.items():
            project, created = Project.objects.get_or_create(
                name=name,
                organisation=orgs["UAT"],
                defaults={
                    "description": f"UAT fixture {fixture} — see the acceptance test guide.",
                    "pathogen": pathogens[stem],
                    "privacy": privacy,
                    "user": users["te-owner"],
                },
            )
            if created:
                self.stdout.write(f"  project: {name} ({fixture}, {privacy})")
            elif project.privacy != privacy:
                project.privacy = privacy
                project.save(update_fields=["privacy"])

            for key, role in UAT_MEMBERSHIPS[name].items():
                # The default manager includes soft-deleted tombstones — the
                # suite's add/remove churn leaves dozens behind — so a naive
                # get_or_create raises MultipleObjectsReturned on re-seed.
                # Mirror add_org_member: filter to live rows explicitly.
                membership = ProjectMembership.objects.filter(
                    user=users[key], project=project, deleted_at__isnull=True
                ).first()
                if membership is None:
                    ProjectMembership.objects.create(
                        user=users[key], project=project, role=role
                    )
                elif membership.role != role:
                    membership.role = role
                    membership.save(update_fields=["role"])
            projects[name] = project
        return projects

    # -- submissions ---------------------------------------------------------

    def _seed_submissions(self, projects: dict[str, Project], users: dict[str, Any]) -> list[Any]:
        """Guide data fixtures → isolates + files. Returns isolate PKs.

        Re-seeding repairs what a previous run changed (RBAC-03 publishes
        the draft, SUBM tests unpublish/delete): statuses and isolate_data
        are reset to the fixture spec, and collection dates are recomputed
        so they always sit inside the dashboard's 12-month window.
        """
        if settings.OBJECT_STORAGE_ENDPOINT:
            s3.ensure_bucket()

        isolate_ids: list[Any] = []
        for project_name, fixtures in UAT_SUBMISSIONS.items():
            project = projects[project_name]
            stem = UAT_PROJECTS[project_name][2]
            for fixture in fixtures:
                owner = users[fixture["owner"]]
                submission, created = Submission.objects.get_or_create(
                    project=project,
                    submission_name=fixture["name"],
                    defaults={"status": fixture["status"], "user": owner},
                )
                if created:
                    self.stdout.write(f"  submission: {project_name} / {fixture['name']}")
                elif submission.status != fixture["status"] or submission.user_id != owner.pk:
                    submission.status = fixture["status"]
                    submission.user = owner
                    submission.save(update_fields=["status", "user", "updated_at"])

                isolates = self._seed_isolates(submission, stem, fixture)
                isolate_ids.extend(isolate.pk for isolate in isolates)
                self._seed_tsv_file(submission, fixture, isolates)
        return isolate_ids

    def _seed_isolates(
        self, submission: Submission, stem: str, fixture: dict[str, Any]
    ) -> list[Isolate]:
        """One isolate per spec row, with sequence file and S3 object.

        Publishable state mirrors ``publish_readiness``: draft isolates are
        VALIDATED with ``object_id`` set (RBAC-03 publishes them), published
        isolates are PUBLISHED (dashboard query filters ``status=published``).
        """
        isolate_status = (
            IsolateStatus.PUBLISHED
            if fixture["status"] == SubmissionStatus.PUBLISHED
            else IsolateStatus.VALIDATED
        )
        isolates: list[Isolate] = []
        current = submission.project.pathogen.schema
        schema = (current.schema if current is not None else None) or {}
        for n in range(1, fixture["isolates"] + 1):
            isolate_id = f"{fixture['prefix']}-{n:03d}"
            data = self._isolate_data(stem, isolate_id, n, schema)
            isolate, created = Isolate.objects.get_or_create(
                submission=submission,
                isolate_id=isolate_id,
                defaults={
                    "isolate_data": data,
                    "tsv_row": n,
                    "status": isolate_status,
                    "object_id": uuid.uuid4(),
                },
            )
            if not created:
                repairs: dict[str, Any] = {}
                if isolate.isolate_data != data:
                    repairs["isolate_data"] = data
                if isolate.status != isolate_status:
                    repairs["status"] = isolate_status
                if isolate.object_id is None:
                    repairs["object_id"] = uuid.uuid4()
                if isolate.deleted_at is not None:
                    repairs["deleted_at"] = None
                if repairs:
                    for field, value in repairs.items():
                        setattr(isolate, field, value)
                    isolate.save(update_fields=[*repairs, "updated_at"])

            fasta = _fasta_bytes(isolate_id)
            file, file_created = SubmissionFile.objects.get_or_create(
                submission=submission,
                filename=f"{isolate_id}.fasta",
                defaults={
                    "isolate": isolate,
                    "file_type": FileType.FASTA,
                    "object_id": isolate.object_id,
                    "file_size": len(fasta),
                },
            )
            if not file_created and (
                file.isolate_id != isolate.pk or file.object_id != isolate.object_id
            ):
                file.isolate = isolate
                file.object_id = isolate.object_id
                file.save(update_fields=["isolate", "object_id"])
            if settings.OBJECT_STORAGE_ENDPOINT:
                s3.put_object(isolate.object_id, fasta, content_type="text/plain")
            isolates.append(isolate)
        return isolates

    def _seed_tsv_file(
        self, submission: Submission, fixture: dict[str, Any], isolates: list[Isolate]
    ) -> None:
        """The submission's metadata TSV row in the Files tab (+ bytes in S3)."""
        payload = _tsv_bytes([isolate.isolate_data or {} for isolate in isolates])
        file, created = SubmissionFile.objects.get_or_create(
            submission=submission,
            filename=f"{fixture['prefix'].lower()}-metadata.tsv",
            defaults={
                "file_type": FileType.TSV,
                "object_id": uuid.uuid4(),
                "file_size": len(payload),
            },
        )
        if settings.OBJECT_STORAGE_ENDPOINT:
            s3.put_object(file.object_id, payload, content_type="text/tab-separated-values")

    @staticmethod
    def _isolate_data(
        stem: str, isolate_id: str, n: int, schema: dict[str, Any]
    ) -> dict[str, Any]:
        """Schema-valid row for pathogen ``stem`` — three layers, so a new
        pathogen needs no branch here:

        1. always: identity, geography, collection date (cycling
           :data:`GEO_SPOTS`/:data:`DATE_OFFSETS` — cross-country rows across
           the last 12 months, which is what the dashboard reads);
        2. :data:`LINEAGES` + :data:`FIXTURE_FIELDS`: the fixture values the
           acceptance suite pins, plus the typing fields the map filters read;
        3. everything the schema still requires: enums are picked (country for
           collectors, a human source where offered, else cycled by row), dates
           from step 1, numbers from ``n``.

        All seven schemas are ``additionalProperties: false``, so a value is
        only written when the schema defines the field — the minimal schemas
        the unit tests write don't declare that, so their rows keep the
        fixture values the suite asserts on. An enum miss falls back to step
        3's pick: a fixture value must never make a row invalid.
        """
        country, province = GEO_SPOTS[(n - 1) % len(GEO_SPOTS)]
        collected = date.today() - timedelta(days=DATE_OFFSETS[(n - 1) % len(DATE_OFFSETS)])
        properties: dict[str, Any] = schema.get("properties") or {}
        closed = schema.get("additionalProperties") is False
        data: dict[str, Any] = {
            "isolate_id": isolate_id,
            "specimen_collector_sample_id": f"COL-{isolate_id}",
            "geo_loc_name_country": country,
            "geo_loc_name_state_province_territory": province,
            "sample_collection_date": collected.isoformat(),
        }

        def put(field: str, value: Any) -> None:
            if closed and field not in properties:
                return
            prop = properties.get(field) or {}
            enum = _enum_values(prop)
            if enum and value not in enum:
                value = _enum_pick(field, prop, country, n)
            data[field] = value

        lineage_values = LINEAGES.get(stem)
        lineage_field = LINEAGE_FIELD.get(stem)
        if lineage_values and lineage_field:
            put(lineage_field, lineage_values[(n - 1) % len(lineage_values)])

        for field, raw in FIXTURE_FIELDS.get(stem, {}).items():
            value = raw[(n - 1) % len(raw)] if isinstance(raw, tuple) else raw
            if isinstance(value, str):
                value = value.format(isolate_id=isolate_id)
            put(field, value)

        collectors = COLLECTORS.get(stem)
        if collectors and (not closed or "sample_collected_by" in properties):
            put(
                "sample_collected_by",
                collectors.get(country) or next(iter(collectors.values())),
            )

        for field in schema.get("required", []):
            if field in data:
                continue
            prop = properties.get(field) or {}
            if _enum_values(prop):
                value = _enum_pick(field, prop, country, n)
            elif prop.get("format") == "date" or field.endswith("_date"):
                value = collected.isoformat()
            elif prop.get("type") == "integer":
                value = n
            elif prop.get("type") == "number":
                value = float(n)
            elif "file_name" in field:
                suffix = "fasta" if "fasta" in field else "tsv"
                value = f"{isolate_id}.{suffix}"
            elif field == "sequenced_by":
                value = "UAT Sequencing Centre"
            elif field == "organism":
                value = PATHOGENS[stem][1]
            else:
                value = f"UAT {field.replace('_', ' ')}"
            put(field, value)

        return data

    def _delete(self) -> None:
        """Unseed — remove everything ``handle`` seeds, plus run leftovers.

        Reverse order of creation: search documents → activity rows →
        submissions (cascades isolates/files) → projects (cascades
        memberships) → organisations → accounts. Pathogens, schemas and
        the global role groups stay (shared with ``seed_dev_data``).
        S3 objects are not swept — the bucket is environment-local.
        """
        from django.db.models import Q

        from apps.activity.models import ActivityLog

        projects = list(
            Project.all_objects.filter(
                Q(name__in=list(UAT_PROJECTS)) | Q(name__startswith="UAT")
            )
        )
        orgs = list(Organisation.all_objects.filter(name__in=[n for n, _ in ORG_NAMES]))
        User = get_user_model()  # noqa: N806
        users = list(
            User.all_objects.filter(
                email__in=[uat_email(k) for k in UAT_ACCOUNTS] + [uat_email("te-xorg")]
            )
        )
        # Submission is not soft-delete (plain manager) — no all_objects here.
        submissions = list(Submission.objects.filter(project__in=projects))

        sub_ids = [str(s.pk) for s in submissions]
        proj_ids = [str(p.pk) for p in projects]
        org_ids = [str(o.pk) for o in orgs]
        user_ids = [str(u.pk) for u in users]

        # Search documents first — no FK cascade reaches Elasticsearch.
        if settings.ELASTICSEARCH_URL and sub_ids:
            from elasticsearch import Elasticsearch

            es = Elasticsearch(settings.ELASTICSEARCH_URL)
            es.delete_by_query(
                index=settings.ELASTICSEARCH_INDEX,
                body={"query": {"terms": {"submission_id": sub_ids}}},
                refresh=True,
            )

        n_activity = ActivityLog.objects.filter(
            resource_id__in=[*sub_ids, *proj_ids, *org_ids, *user_ids]
        ).delete()[0]

        with transaction.atomic():
            for s in submissions:
                s.delete()  # Submission is a plain model — delete() is hard
            for p in projects:
                p.hard_delete()  # soft-delete model; cascades memberships
            for o in orgs:
                o.hard_delete()  # soft-delete model; cascades memberships
            for u in users:
                u.hard_delete()

        self.stdout.write(
            self.style.SUCCESS(
                f"Unseeded: {len(users)} accounts, {len(orgs)} organisations, "
                f"{len(projects)} projects, {len(submissions)} submissions "
                f"(+ isolates/files), {n_activity} activity rows; search "
                "documents swept."
            )
        )

    def _index_search(self, isolate_ids: list[Any]) -> None:
        """Push fixtures into Elasticsearch — only when it's configured.

        Test settings leave ``ELASTICSEARCH_URL`` empty (the suite asserts
        on DB rows, not documents), so this is a no-op there; the local
        cluster and staging have it set, which is what makes the isolates
        table and dashboard show the fixtures.
        """
        if not settings.ELASTICSEARCH_URL:
            self.stdout.write("  (ELASTICSEARCH_URL empty — skipped search indexing)")
            return
        indexed = index_isolates_now(isolate_ids)
        self.stdout.write(f"  search: indexed {indexed} isolates")


def _fasta_bytes(isolate_id: str) -> bytes:
    """A minimal valid FASTA record — sequence content is not under test."""
    return f">{isolate_id}\n{'ACGT' * 30}\n".encode()


def _enum_values(prop: dict[str, Any]) -> list[Any] | None:
    """The enum a property constrains to — top level, or inside ``oneOf``/
    ``anyOf`` (malariaVector's ``organism`` is a oneOf of an enum branch and
    an empty-string branch, which a naive ``prop["enum"]`` misses)."""
    if prop.get("enum"):
        return list(prop["enum"])
    for branch in (*prop.get("oneOf", []), *prop.get("anyOf", [])):
        if isinstance(branch, dict) and branch.get("enum"):
            return list(branch["enum"])
    return None


def _enum_pick(field: str, prop: dict[str, Any], country: str, n: int) -> Any:
    """A valid enum value for a generated field.

    Collectors must name the isolate's country (the ~164 options are
    country-tagged), a specimen source should be human clinical when the
    schema offers one, everything else cycles by row — deterministic, so a
    re-seed reproduces the same rows.
    """
    enum = _enum_values(prop) or []
    prefer = None
    if field == "sample_collected_by":
        prefer = next((v for v in enum if country.lower() in str(v).lower()), None)
    elif field == "specimen_source_material_category":
        prefer = next((v for v in enum if "human" in str(v).lower()), None)
    if prefer is not None:
        return prefer
    return enum[(n - 1) % len(enum)]


def _tsv_bytes(rows: list[dict[str, Any]]) -> bytes:
    """Tab-separated export of ``rows`` (union of keys, first-seen order)."""
    if not rows:
        return b""
    headers: list[str] = []
    for row in rows:
        for key in row:
            if key not in headers:
                headers.append(key)
    lines = ["\t".join(headers)]
    lines.extend("\t".join(str(row.get(header, "")) for header in headers) for row in rows)
    return ("\n".join(lines) + "\n").encode()
