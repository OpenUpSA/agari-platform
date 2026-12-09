"""``seed_uat_data``: the UAT fixture set from the acceptance-testing guide.

The guide (section 2) names every account, organisation, project and data
fixture this command creates; the suite pins that mapping so a re-seed cannot
silently drift away from what the testers were told to expect.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from io import StringIO

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from apps.core.enums import FileType, IsolateStatus, Privacy, ProjectRole, SubmissionStatus
from apps.core.management.commands.seed_uat_data import (
    UAT_ACCOUNTS,
    UAT_PROJECTS,
    UAT_SUBMISSIONS,
    uat_email,
)
from apps.organisations.models import Organisation, OrganisationMembership
from apps.projects.models import Project, ProjectMembership
from apps.submissions.models import Isolate, Submission, SubmissionFile
from apps.submissions.services import publish_readiness

pytestmark = pytest.mark.django_db

User = get_user_model()


def run(*args: str, **kwargs) -> str:
    # The suite runs with DEBUG=False, so the production guard needs override.
    args = (*args, "--force") if "--force" not in args else args
    out = StringIO()
    call_command("seed_uat_data", *args, stdout=out, stderr=out, **kwargs)
    return out.getvalue()


@pytest.fixture
def schemas_dir(tmp_path):
    """Minimal schema files for every pathogen the seed loads —
    ``load_pathogens`` insists on all seven. Their rows only have to satisfy
    these minimal schemas here; ``test_all_seven_pathogens_seed_schema_valid_rows``
    covers the real ones that ship with the platform."""
    from apps.pathogens.system_seed import PATHOGENS

    for stem in PATHOGENS:
        (tmp_path / f"{stem}.json").write_text(
            json.dumps({"type": "object", "properties": {"isolate_id": {"type": "string"}}})
        )
    return tmp_path


def test_accounts_and_organisations(schemas_dir):
    run("--schemas-dir", str(schemas_dir))

    # Every persona from the guide's account table exists and is active…
    for key in UAT_ACCOUNTS:
        user = User.objects.get(email=uat_email(key))
        assert user.accepted_terms and user.accepted_governance
        assert user.is_active is (key != "te-dis"), f"{key} active state wrong"

    # …TE-DIS is disabled, and the invitee is deliberately absent.
    assert not User.objects.filter(email="te-invitee@agari.localhost").exists()

    # Org roles: owner/admin/contributor/viewer real, project folks partial.
    test_org = Organisation.objects.get(name="UAT Test Organisation")
    expected_roles = {key: role for key, (_, _, role) in UAT_ACCOUNTS.items() if role}
    for key, role in expected_roles.items():
        membership = OrganisationMembership.objects.get(
            organisation=test_org, user__email=uat_email(key)
        )
        assert membership.role == role, f"{key} org role"

    # TE-NONE has no org row at all (T2 decision: no private visibility).
    assert not OrganisationMembership.objects.filter(
        organisation=test_org, user__email=uat_email("te-none")
    ).exists()

    # TE-XORG owns the second organisation only.
    cross_org = Organisation.objects.get(name="UAT Cross Organisation")
    xorg = User.objects.get(email=uat_email("te-xorg"))
    assert cross_org.owner_id == xorg.pk
    assert not OrganisationMembership.objects.filter(organisation=test_org, user=xorg).exists()


def test_projects_and_memberships(schemas_dir):
    run("--schemas-dir", str(schemas_dir))

    expected_privacy = {
        "Project A": Privacy.PRIVATE,
        "Project B": Privacy.SEMI_PRIVATE,
        "Public Project": Privacy.PUBLIC,
    }
    for name, privacy in expected_privacy.items():
        project = Project.objects.get(name=name, organisation__name="UAT Test Organisation")
        assert project.privacy == privacy, f"{name} privacy"
        assert project.pathogen is not None, f"{name} pathogen"
        assert project.user.email == uat_email("te-owner")

    # Mapping table: A has four members, B only c1+view (c2 unassigned), public none.
    def roles(name: str) -> dict[str, str]:
        project = Project.objects.get(name=name)
        return {
            membership.user.email: membership.role
            for membership in ProjectMembership.objects.filter(project=project)
        }

    project_a = roles("Project A")
    assert project_a == {
        uat_email("te-padm"): ProjectRole.ADMIN,
        uat_email("te-c1"): ProjectRole.CONTRIBUTOR,
        uat_email("te-c2"): ProjectRole.CONTRIBUTOR,
        uat_email("te-view"): ProjectRole.VIEWER,
    }
    assert roles("Project B") == {
        uat_email("te-c1"): ProjectRole.CONTRIBUTOR,
        uat_email("te-view"): ProjectRole.VIEWER,
    }
    assert roles("Public Project") == {}


def test_reseed_is_idempotent_and_repairs(schemas_dir):
    run("--schemas-dir", str(schemas_dir))
    counts = (
        User.objects.count(),
        Organisation.objects.count(),
        Project.objects.count(),
        ProjectMembership.objects.count(),
        Submission.objects.count(),
        Isolate.objects.count(),
        SubmissionFile.objects.count(),
    )

    # A previous run's damage: someone disabled te-c1 (RBAC-07 does this)
    # and unpublished the draft (SUBM-08 does this).
    User.objects.filter(email=uat_email("te-c1")).update(is_active=False)
    Submission.objects.filter(submission_name="UAT-A draft").update(
        status=SubmissionStatus.PUBLISHED
    )

    run("--schemas-dir", str(schemas_dir))

    assert counts == (
        User.objects.count(),
        Organisation.objects.count(),
        Project.objects.count(),
        ProjectMembership.objects.count(),
        Submission.objects.count(),
        Isolate.objects.count(),
        SubmissionFile.objects.count(),
    )
    # The re-seed re-activated te-c1 but kept TE-DIS disabled, and reset
    # the draft to its fixture state.
    assert User.objects.get(email=uat_email("te-c1")).is_active is True
    assert User.objects.get(email=uat_email("te-dis")).is_active is False
    assert Submission.objects.get(submission_name="UAT-A draft").status == SubmissionStatus.DRAFT


def test_submissions_and_isolates(schemas_dir):
    run("--schemas-dir", str(schemas_dir))

    # Fixture rows exist per spec: statuses, owners, isolate counts.
    for project_name, fixtures in UAT_SUBMISSIONS.items():
        project = Project.objects.get(name=project_name)
        for fixture in fixtures:
            submission = Submission.objects.get(project=project, submission_name=fixture["name"])
            assert submission.status == fixture["status"], f"{fixture['name']} status"
            assert submission.user.email == uat_email(fixture["owner"])
            isolates = Isolate.objects.filter(submission=submission)
            assert isolates.count() == fixture["isolates"], f"{fixture['name']} count"

    # The draft is publishable (RBAC-03: Project Admin publishes a
    # contributor's draft) — publish_readiness counts VALIDATED + object_id.
    draft = Submission.objects.get(submission_name="UAT-A draft")
    ready, total = publish_readiness(draft)
    assert (ready, total) == (2, 2)

    # Published isolates carry PUBLISHED status (the dashboard query filters
    # status=published) and every isolate has sequence data + a file row.
    for isolate in Isolate.objects.all():
        if isolate.submission.status == SubmissionStatus.PUBLISHED:
            assert isolate.status == IsolateStatus.PUBLISHED
        assert isolate.object_id is not None
        assert SubmissionFile.objects.filter(isolate=isolate, file_type=FileType.FASTA).exists()
    # One TSV metadata row per submission, too.
    assert SubmissionFile.objects.filter(file_type=FileType.TSV).count() == sum(
        len(fixtures) for fixtures in UAT_SUBMISSIONS.values()
    )


def test_fixture_geo_dates_and_lineage(schemas_dir):
    run("--schemas-dir", str(schemas_dir))

    # Dashboard material (DASH-01/02): two countries × two regions each,
    # collection dates inside the last 12 months (window never goes stale
    # because re-seeding recomputes them).
    countries: dict[str, set[str]] = {}
    cutoff = date.today() - timedelta(days=365)
    for isolate in Isolate.objects.all():
        data = isolate.isolate_data
        countries.setdefault(data["geo_loc_name_country"], set()).add(
            data["geo_loc_name_state_province_territory"]
        )
        assert date.fromisoformat(data["sample_collection_date"]) > cutoff
    assert set(countries) == {"South Africa", "Kenya"}
    assert all(len(provinces) >= 2 for provinces in countries.values())

    # DASH-03 material: mpox/sarscov isolates carry the lineage facet field
    # the dashboard queries (cholera/ecoli have no clade field — only
    # lineage_name).
    mpox = Isolate.objects.filter(submission__project__name="Project B")
    assert all(i.isolate_data.get("lineage_clade_name") for i in mpox)
    cholera = Isolate.objects.filter(submission__project__name="Project A")
    assert all("lineage_name" in i.isolate_data for i in cholera)
    ecoli = Isolate.objects.filter(submission__project__name="Project C")
    assert all(i.isolate_data.get("lineage_name") for i in ecoli)
    assert all(i.isolate_data.get("fasta_file_name") for i in ecoli)

    # Schema-required enums land in isolate_data (mpox collector, organism…).
    sample = mpox.first().isolate_data
    assert sample["organism"] == "Mpox virus"
    ecoli_sample = ecoli.first().isolate_data
    assert ecoli_sample["organism"] == "Escherichia coli"
    assert ecoli_sample["biospecimen"] == "Feces/Stool"
    assert (
        "South Africa" in sample["sample_collected_by"] or "Kenya" in sample["sample_collected_by"]
    )


def test_all_seven_pathogens_seed_schema_valid_rows():
    """``_isolate_data`` is the only source of fixture rows: run the seed
    against the schemas that ship with the platform, and every pathogen's
    isolates must validate against their own schema — no branch, no
    sarscov-shaped rows leaking into a klebsiella project."""
    from apps.pathogens.system_seed import PACKAGED_SCHEMAS_DIR, PATHOGENS
    from apps.submissions.schemas import validate_row

    run("--schemas-dir", str(PACKAGED_SCHEMAS_DIR))

    for stem, (name, _) in PATHOGENS.items():
        schema = json.loads((PACKAGED_SCHEMAS_DIR / f"{stem}.json").read_text())
        project = Project.objects.get(pathogen__name=name)
        isolates = list(Isolate.objects.filter(submission__project=project))
        assert isolates, f"{stem}: no samples seeded"
        for isolate in isolates:
            ok, errors = validate_row(isolate.isolate_data or {}, 1, schema)
            assert ok, f"{stem} {isolate.isolate_id}: {errors}"

    # Dashboard material for the three pathogens the guide never named:
    # typing fields (klebsiella) and the lineage facet (malaria) are populated.
    kleb = {row["K_type"] for row in _rows("Project D")}
    assert kleb <= {"K1", "K2", "K57"} and kleb
    for project_name in ("Project E", "Project F"):
        rows = _rows(project_name)
        assert rows and all(row.get("lineage_clade_name") for row in rows), project_name


def _rows(project_name: str) -> list[dict]:
    return [
        isolate.isolate_data or {}
        for isolate in Isolate.objects.filter(submission__project__name=project_name)
    ]


def test_refuses_without_force(schemas_dir):
    # The suite runs with DEBUG=False: the production guard must fire.
    out = StringIO()
    with pytest.raises(CommandError, match="force"):
        call_command("seed_uat_data", "--schemas-dir", str(schemas_dir), stdout=out, stderr=out)


def test_requires_schemas_dir():
    out = StringIO()
    with pytest.raises(CommandError, match="schemas-dir"):
        call_command("seed_uat_data", "--force", "--schemas-dir", "", stdout=out, stderr=out)


def test_reseed_tolerates_membership_tombstones(schemas_dir):
    """Suite add/remove churn leaves soft-deleted membership rows; re-seed
    must filter to live rows (a naive get_or_create raises
    MultipleObjectsReturned once tombstones accumulate)."""
    from apps.projects.models import ProjectMembership

    run("--schemas-dir", str(schemas_dir))
    row = ProjectMembership.objects.filter(
        project__name="Project A", deleted_at__isnull=True
    ).first()
    assert row is not None
    row.soft_delete()

    run("--schemas-dir", str(schemas_dir))  # must repair, not crash

    live = ProjectMembership.objects.filter(
        user=row.user, project=row.project, deleted_at__isnull=True
    )
    assert live.count() == 1
    assert live.first().role == row.role


def test_delete_unseeds_then_reseed_restores(schemas_dir):
    """--delete reverses the seed exactly; a re-seed brings it all back."""
    from apps.pathogens.models import Pathogen

    run("--schemas-dir", str(schemas_dir))
    seeded_subs = Submission.objects.count()
    seeded_users = User.objects.filter(email__startswith="te-").count()
    assert seeded_subs > 0
    assert seeded_users == len(UAT_ACCOUNTS) + 1  # + te-xorg

    out = run("--delete")
    assert "Unseeded" in out

    # Everything the command creates is gone…
    assert not User.objects.filter(email__startswith="te-").exists()
    assert not Organisation.objects.filter(name__startswith="UAT ").exists()
    assert not Project.objects.exists()
    assert not Submission.objects.exists()
    assert not Isolate.objects.exists()
    assert not ProjectMembership.objects.exists()
    assert not OrganisationMembership.objects.exists()

    # …while fixtures shared with seed_dev_data survive.
    assert Pathogen.objects.exists()

    # A re-seed restores the full fixture set.
    run("--schemas-dir", str(schemas_dir))
    assert User.objects.filter(email__startswith="te-").count() == seeded_users
    assert Submission.objects.count() == seeded_subs
    assert Project.objects.count() == len(UAT_PROJECTS)


def test_the_seed_indexes_every_project_when_search_is_configured(schemas_dir, search):
    output = run("--schemas-dir", str(schemas_dir))

    assert f"search: synced {len(UAT_PROJECTS)} projects" in output
    indexed = set(search.documents)
    assert indexed, "the seed must push its isolates into the index"
    assert indexed <= {str(pk) for pk in Isolate.objects.values_list("pk", flat=True)}


def test_the_seed_reports_a_project_the_index_refused(schemas_dir, search, monkeypatch):
    monkeypatch.setattr("apps.core.management.commands.seed_uat_data.sync", lambda kind, key: False)

    output = run("--schemas-dir", str(schemas_dir))

    assert "search: sync failed for" in output


def test_reseed_repairs_projects_memberships_isolates_and_files(schemas_dir):
    run("--schemas-dir", str(schemas_dir))
    project = Project.objects.get(name=next(iter(UAT_PROJECTS)))
    original_privacy = project.privacy
    membership = ProjectMembership.objects.filter(project=project).first()
    original_role = membership.role
    isolate = Isolate.objects.filter(submission__project=project).first()
    original = (isolate.isolate_data, isolate.status)
    fasta = SubmissionFile.objects.get(isolate=isolate)

    # What the suite's own tests leave behind.
    Project.objects.filter(pk=project.pk).update(
        privacy=Privacy.PRIVATE if original_privacy != Privacy.PRIVATE else Privacy.PUBLIC
    )
    ProjectMembership.objects.filter(pk=membership.pk).update(
        role=ProjectRole.VIEWER if original_role != ProjectRole.VIEWER else ProjectRole.ADMIN
    )
    Isolate.objects.filter(pk=isolate.pk).update(
        isolate_data={"edited": True},
        status=IsolateStatus.ERROR,
        object_id=None,
        deleted_at=timezone.now(),
    )
    SubmissionFile.objects.filter(pk=fasta.pk).update(isolate=None)

    run("--schemas-dir", str(schemas_dir))

    project.refresh_from_db()
    membership.refresh_from_db()
    isolate.refresh_from_db()
    fasta.refresh_from_db()
    assert project.privacy == original_privacy
    assert membership.role == original_role
    assert (isolate.isolate_data, isolate.status) == original
    assert isolate.object_id is not None and isolate.deleted_at is None
    assert (fasta.isolate_id, fasta.object_id) == (isolate.pk, isolate.object_id)


def test_refuses_a_schemas_dir_that_is_not_a_directory(tmp_path):
    with pytest.raises(CommandError, match="is not a directory"):
        run("--schemas-dir", str(tmp_path / "missing"))


def test_generated_rows_fill_every_kind_of_required_field():
    from apps.core.management.commands.seed_uat_data import (
        PATHOGENS,
        Command,
        _tsv_bytes,
    )

    stem = next(iter(PATHOGENS))
    required = {
        "count": {"type": "integer"},
        "ratio": {"type": "number"},
        "raw_fasta_file_name": {"type": "string"},
        "metadata_file_name": {"type": "string"},
        "sequenced_by": {"type": "string"},
        "organism": {"type": "string"},
        "free_text_note": {"type": "string"},
        "received_date": {"type": "string"},
        "specimen_source_material_category": {
            "oneOf": [{"type": "string", "maxLength": 0}, {"enum": ["Soil", "Human stool"]}]
        },
    }
    schema = {"type": "object", "properties": required, "required": list(required)}

    row = Command._isolate_data(stem, "ISO-1", 2, schema)

    assert row["count"] == 2 and row["ratio"] == 2.0
    assert row["raw_fasta_file_name"] == "ISO-1.fasta"
    assert row["metadata_file_name"] == "ISO-1.tsv"
    assert row["sequenced_by"] == "UAT Sequencing Centre"
    assert row["organism"] == PATHOGENS[stem][1]
    assert row["free_text_note"] == "UAT free text note"
    assert row["received_date"] == row["sample_collection_date"]
    assert row["specimen_source_material_category"] == "Human stool"
    assert _tsv_bytes([]) == b""
