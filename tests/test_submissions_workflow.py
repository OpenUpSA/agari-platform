"""End-to-end submission workflow over HTTP.

This is the test that proves the platform actually works: create a project,
upload a TSV and a FASTA file, validate, publish and download — the exact
journey the React client drives. Everything external is faked (see
``conftest``) and the task queue runs inline, so a passing run means the views,
services, worker, storage layer and serialisers all agree with each other.
"""

from __future__ import annotations

import json
import uuid

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from apps.core.enums import IsolateStatus, SubmissionStatus
from apps.submissions.models import Isolate, Submission, SubmissionFile
from tests.conftest import add_project_member

pytestmark = pytest.mark.django_db

WORKFLOW_SCHEMA = {
    "type": "object",
    "required": ["isolate_id", "sample_id", "fasta_file_name", "fasta_header_name"],
    "properties": {
        "isolate_id": {"type": "string", "x-hint": "Unique isolate identifier"},
        "sample_id": {"type": "string"},
        "collection_date": {"type": "string", "format": "date"},
        "fasta_file_name": {"type": "string"},
        "fasta_header_name": {"type": "string"},
        # Declared but absent from the happy-path file: a non-numeric value here
        # is the simplest way to provoke a schema error.
        "n_isolates": {"type": "integer"},
    },
}

TSV = (
    "isolate_id\tsample_id\tcollection_date\tfasta_file_name\tfasta_header_name\n"
    "ISO-1\tSAMPLE-1\t2024-01-05\tsequences.fa\tISO-1\n"
    "ISO-2\tSAMPLE-2\t2024-02-06\tsequences.fa\tISO-2\n"
)

FASTA = ">ISO-1 first isolate\nACGTACGTACGTACGTACGT\n>ISO-2 second isolate\nTTTTGGGGCCCCAAAATTTT\n"


def upload(name: str, content: str) -> SimpleUploadedFile:
    return SimpleUploadedFile(name, content.encode(), content_type="text/plain")


@pytest.fixture
def project(organisation, pathogen, user_factory):
    """A private project whose pathogen schema matches the workflow fixtures."""
    from apps.core.enums import Privacy
    from apps.pathogens.models import Schema
    from apps.projects.models import Project

    pathogen.schemas.all().delete()
    schema = Schema.objects.create(pathogen=pathogen, name="workflow", schema=WORKFLOW_SCHEMA)
    pathogen.schema = schema
    pathogen.save(update_fields=["schema"])

    project = Project.objects.create(
        name="Cholera surveillance",
        organisation=organisation,
        pathogen=pathogen,
        privacy=Privacy.PRIVATE,
        user=user_factory("creator@example.org"),
    )
    add_project_member(project, user_factory("project-owner@example.org"), "project-admin")
    return project


@pytest.fixture
def contributor(project, user_factory):
    """A project contributor: may upload and validate, but not manage members."""
    user = user_factory("contributor@example.org")
    add_project_member(project, user, "project-contributor")
    return user


@pytest.fixture
def base(project):
    """List/detail routes."""
    return f"/projects/{project.pk}/submissions"


@pytest.fixture
def writes(project):
    """Upload/validate/publish/isolate routes — the legacy ``submissions`` spelling."""
    return f"/projects/{project.pk}/submissions"


@pytest.fixture
def submission(api, authenticate, contributor, base) -> Submission:
    authenticate(contributor)
    response = api.post(
        base,
        {"submission_name": "Batch 1", "user_id": str(contributor.pk)},
        format="json",
    )
    assert response.status_code == 201, response.data
    return Submission.objects.get(pk=response.data["submission"]["id"])


# ---------------------------------------------------------------------------
# Creating and listing
# ---------------------------------------------------------------------------
@pytest.mark.critical
def test_create_submission(api, authenticate, contributor, project, base, submission):
    assert submission.submission_name == "Batch 1"
    assert submission.status == SubmissionStatus.DRAFT
    assert submission.user_id == contributor.pk
    assert submission.project_id == project.pk


@pytest.mark.critical
def test_create_submission_requires_a_name(api, authenticate, contributor, base):
    authenticate(contributor)

    response = api.post(base, {"user_id": str(contributor.pk)}, format="json")

    assert response.status_code == 400
    assert response.data == {"error": "submission_name is required"}


def test_create_submission_rejects_an_empty_body(api, authenticate, contributor, base):
    authenticate(contributor)

    response = api.post(base, {}, format="json")

    assert response.status_code == 400
    assert response.data == {"error": "No JSON data provided"}


def test_create_submission_rejects_a_scalar_body(api, authenticate, contributor, base):
    authenticate(contributor)

    response = api.post(base, data=json.dumps("not-an-object"), content_type="application/json")

    assert response.status_code == 400
    assert response.data == {"error": "No JSON data provided"}


def test_list_submissions_returns_the_created_row(api, authenticate, contributor, base, submission):
    authenticate(contributor)

    response = api.get(base)

    assert response.status_code == 200
    assert response.data["total"] == 1
    assert response.data["submissions"][0]["id"] == str(submission.pk)


def test_a_stranger_cannot_see_the_project(api, authenticate, plain_user, base):
    authenticate(plain_user)

    response = api.get(base)

    # The legacy API answered 404 rather than 403 for a project you cannot see.
    assert response.status_code in {403, 404}


def test_a_public_project_is_readable_by_any_authenticated_user(
    api, authenticate, plain_user, project, base
):
    """The legacy public-project shortcut for ``view_project_submissions``."""
    from apps.core.enums import Privacy

    project.privacy = Privacy.PUBLIC
    project.save(update_fields=["privacy"])
    authenticate(plain_user)

    response = api.get(base)

    assert response.status_code == 200
    assert response.data["total"] == 0


def test_missing_submission_is_a_404(api, authenticate, contributor, base):
    authenticate(contributor)

    response = api.get(f"{base}/{uuid.uuid4()}")

    assert response.status_code == 404
    assert response.data == {"error": "Submission not found"}


def test_rename_submission(api, authenticate, contributor, base, submission):
    authenticate(contributor)

    response = api.put(f"{base}/{submission.pk}", {"submission_name": "Renamed"}, format="json")

    assert response.status_code == 200
    assert response.data["message"] == "Submission updated successfully"
    submission.refresh_from_db()
    assert submission.submission_name == "Renamed"


# ---------------------------------------------------------------------------
# Uploading
# ---------------------------------------------------------------------------
@pytest.mark.critical
def test_upload_tsv_and_fasta(api, writes, authenticate, contributor, submission, object_store):
    authenticate(contributor)
    url = f"{writes}/{submission.pk}/files"

    first = api.post(url, {"file": upload("isolates.tsv", TSV)}, format="multipart")
    assert first.status_code == 201, first.data
    assert first.data["message"] == "File uploaded successfully"
    assert first.data["file"]["filename"] == "isolates.tsv"
    assert first.data["file"]["file_type"] == "tsv"
    assert first.data["submission_id"] == str(submission.pk)

    second = api.post(url, {"file": upload("sequences.fa", FASTA)}, format="multipart")
    assert second.status_code == 201, second.data
    assert second.data["file"]["file_type"] == "fasta"

    assert SubmissionFile.objects.filter(submission=submission).count() == 2
    assert len(object_store.objects) == 2


def test_duplicate_upload_is_skipped_with_a_200(
    api, writes, authenticate, contributor, submission, object_store
):
    authenticate(contributor)
    url = f"{writes}/{submission.pk}/files"

    api.post(url, {"file": upload("isolates.tsv", TSV)}, format="multipart")
    again = api.post(url, {"file": upload("isolates.tsv", TSV)}, format="multipart")

    assert again.status_code == 200
    assert again.data["message"] == (
        "File with same name and content already exists. Skipping upload."
    )
    assert SubmissionFile.objects.filter(submission=submission).count() == 1
    assert len(object_store.objects) == 1


def test_upload_rejects_an_unknown_extension(api, writes, authenticate, contributor, submission):
    authenticate(contributor)

    response = api.post(
        f"{writes}/{submission.pk}/files", {"file": upload("notes.pdf", "x")}, format="multipart"
    )

    assert response.status_code == 400
    assert response.data == {"error": "File must be TSV or FASTA format"}


def test_upload_requires_a_file(api, writes, authenticate, contributor, submission):
    authenticate(contributor)

    response = api.post(f"{writes}/{submission.pk}/files", {}, format="multipart")

    assert response.status_code == 400
    assert response.data == {"error": "No file provided"}


def test_upload_is_allowed_while_validating_but_not_after_finalisation(
    api, writes, authenticate, contributor, submission, object_store
):
    """``validating`` is still uploadable — the legacy set is draft/error/validating/validated."""
    authenticate(contributor)
    url = f"{writes}/{submission.pk}/files"
    Submission.objects.filter(pk=submission.pk).update(status=SubmissionStatus.VALIDATING)

    allowed = api.post(url, {"file": upload("isolates.tsv", TSV)}, format="multipart")
    assert allowed.status_code == 201, allowed.data

    Submission.objects.filter(pk=submission.pk).update(status=SubmissionStatus.FINALISED)
    refused = api.post(url, {"file": upload("sequences.fa", FASTA)}, format="multipart")

    assert refused.status_code == 400
    assert refused.data == {"error": "Cannot upload files to submission in status: finalised."}


def test_delete_file_removes_the_object(
    api, writes, authenticate, contributor, submission, object_store
):
    authenticate(contributor)
    uploaded = api.post(
        f"{writes}/{submission.pk}/files",
        {"file": upload("isolates.tsv", TSV)},
        format="multipart",
    )
    file_id = uploaded.data["file"]["id"]
    assert len(object_store.objects) == 1

    response = api.delete(f"{writes}/{submission.pk}/files/{file_id}")

    assert response.status_code == 200
    assert response.data["message"] == "File deleted successfully"
    assert SubmissionFile.objects.filter(pk=file_id).count() == 0
    assert object_store.objects == {}


def test_delete_file_is_refused_once_isolates_reference_it(
    api, writes, authenticate, contributor, submission, object_store
):
    authenticate(contributor)
    uploaded = api.post(
        f"{writes}/{submission.pk}/files",
        {"file": upload("sequences.fa", FASTA)},
        format="multipart",
    )
    record = SubmissionFile.objects.get(pk=uploaded.data["file"]["id"])
    Isolate.objects.create(
        submission=submission,
        isolate_id="ISO-9",
        object_id=record.object_id,
        isolate_data={"isolate_id": "ISO-9"},
        tsv_row=1,
    )

    response = api.delete(f"{writes}/{submission.pk}/files/{record.pk}")

    assert response.status_code == 400
    assert "1 isolates reference this object" in response.data["error"]
    assert SubmissionFile.objects.filter(pk=record.pk).exists()


# ---------------------------------------------------------------------------
# Validating
# ---------------------------------------------------------------------------
def test_validate_requires_a_tsv_file(api, writes, authenticate, contributor, submission):
    authenticate(contributor)

    response = api.post(f"{writes}/{submission.pk}/validate", {}, format="json")

    assert response.status_code == 400
    assert response.data == {
        "status": "error",
        "validation_errors": ["Exactly 1 TSV file required, found 0"],
    }
    submission.refresh_from_db()
    assert submission.status == SubmissionStatus.ERROR


def test_validate_conflicts_with_a_running_validation(
    api, writes, authenticate, contributor, submission
):
    authenticate(contributor)
    Submission.objects.filter(pk=submission.pk).update(status=SubmissionStatus.VALIDATING)

    response = api.post(f"{writes}/{submission.pk}/validate", {}, format="json")

    assert response.status_code == 409
    assert response.data == {"error": "Validation already in progress for this submission"}
    submission.refresh_from_db()
    assert submission.status == SubmissionStatus.VALIDATING


@pytest.mark.critical
def test_validate_and_worker_run_end_to_end(
    api, writes, authenticate, contributor, submission, object_store, search
):
    """The full journey: upload → validate → sequence check → publish → download."""
    authenticate(contributor)
    files = f"{writes}/{submission.pk}/files"
    api.post(files, {"file": upload("isolates.tsv", TSV)}, format="multipart")
    api.post(files, {"file": upload("sequences.fa", FASTA)}, format="multipart")

    # -- validate ---------------------------------------------------------
    response = api.post(f"{writes}/{submission.pk}/validate", {}, format="json")

    assert response.status_code == 200, response.data
    assert response.data["total_isolates"] == 2
    assert response.data["schema_errors"] == 0
    assert response.data["validated_isolates"] == 2
    assert response.data["validation_errors"] == []

    submission.refresh_from_db()
    # The queue runs inline in tests, so the sequence worker has already settled.
    assert submission.status == SubmissionStatus.VALIDATED

    isolates = list(Isolate.objects.filter(submission=submission).order_by("tsv_row"))
    assert [isolate.isolate_id for isolate in isolates] == ["ISO-1", "ISO-2"]
    assert [isolate.tsv_row for isolate in isolates] == [1, 2]
    assert isolates[0].isolate_data["sample_id"] == "SAMPLE-1"
    assert all(isolate.status == IsolateStatus.VALIDATED for isolate in isolates)
    assert all(isolate.object_id for isolate in isolates), "the worker stored each sequence"

    # Two uploaded files plus one FASTA per isolate.
    assert len(object_store.objects) == 4

    # The worker indexed the isolates into Elasticsearch.
    assert set(search.documents) == {str(isolate.pk) for isolate in isolates}
    indexed = search.documents[str(isolates[0].pk)]
    assert indexed["isolate_id"] == "ISO-1"
    assert indexed["project_id"] == str(submission.project_id)
    assert indexed["visibility"] == submission.project.privacy
    assert "isolate_data" not in indexed, "the payload is flattened"

    # -- validation status ------------------------------------------------
    status_response = api.get(f"{writes}/{submission.pk}/validate")

    assert status_response.status_code == 200
    assert status_response.data["status"] == SubmissionStatus.VALIDATED
    assert status_response.data["validated"] == 2
    assert status_response.data["error_count"] == 0
    assert status_response.data["project_name"] == submission.project.name
    assert status_response.data["visibility"] == submission.project.privacy

    # -- isolates ---------------------------------------------------------
    listing = api.get(f"{writes}/{submission.pk}/isolates")

    assert listing.status_code == 200, listing.data
    assert listing.data["total"] == 2
    assert {row["isolate_id"] for row in listing.data["isolates"]} == {"ISO-1", "ISO-2"}

    single = api.get(f"{writes}/{submission.pk}/isolates/{isolates[0].pk}")
    assert single.status_code == 200
    assert single.data["isolate_id"] == "ISO-1"

    # -- publish ----------------------------------------------------------
    publish = api.post(f"{writes}/{submission.pk}/publish")

    assert publish.status_code == 200
    assert publish.data == {"message": "Submission published successfully with 2 isolates"}
    assert (
        Isolate.objects.filter(submission=submission, status=IsolateStatus.PUBLISHED).count() == 2
    )

    # -- download ---------------------------------------------------------
    download = api.post(
        "/download/isolates",
        {"isolates": [str(isolate.pk) for isolate in isolates]},
        format="json",
    )

    assert download.status_code == 200, download.data
    header, *rows = download.data["tsv_data"].strip().split("\n")
    assert header.split("\t") == [
        "isolate_id",
        "sample_id",
        "collection_date",
        "fasta_file_name",
        "fasta_header_name",
    ]
    assert len(rows) == 2
    assert rows[0].split("\t")[0] == "ISO-1"
    assert [link["isolate_id"] for link in download.data["download_links"]] == ["ISO-1", "ISO-2"]
    assert download.data["download_links"][0]["download_url"].startswith(
        "http://object-store.test/"
    )
    assert download.data["download_links"][0]["project_name"] == submission.project.name

    # -- unpublish --------------------------------------------------------
    unpublish = api.post(f"{writes}/{submission.pk}/unpublish")

    assert unpublish.status_code == 200
    assert unpublish.data == {
        "message": "Submission unpublished successfully. 2 isolates reverted to validated status"
    }
    assert (
        Isolate.objects.filter(submission=submission, status=IsolateStatus.VALIDATED).count() == 2
    )


@pytest.mark.critical
def test_validate_records_schema_errors_instead_of_failing(
    api, writes, authenticate, contributor, submission, object_store
):
    authenticate(contributor)
    broken = (
        "isolate_id\tsample_id\tcollection_date\tfasta_file_name\tfasta_header_name\tn_isolates\n"
        "ISO-3\tSAMPLE-3\t2024-03-07\tsequences.fa\tISO-3\tnot-a-number\n"
    )
    api.post(
        f"{writes}/{submission.pk}/files",
        {"file": upload("isolates.tsv", broken)},
        format="multipart",
    )
    api.post(
        f"{writes}/{submission.pk}/files",
        {"file": upload("sequences.fa", FASTA)},
        format="multipart",
    )

    response = api.post(f"{writes}/{submission.pk}/validate", {}, format="json")

    assert response.status_code == 200, response.data
    assert response.data["total_isolates"] == 1
    assert response.data["schema_errors"] == 1
    assert response.data["validated_isolates"] == 0

    errors = response.data["validation_errors"][0]
    assert errors[0]["row"] == 1
    assert errors[0]["field"] == "n_isolates"
    assert errors[0]["invalid_value"] == "not-a-number"

    submission.refresh_from_db()
    assert submission.status == SubmissionStatus.ERROR
    isolate = Isolate.objects.get(submission=submission)
    assert isolate.status == IsolateStatus.ERROR
    assert isolate.error


@pytest.mark.critical
def test_validate_flags_a_duplicate_isolate_id_within_the_tsv(
    api, writes, authenticate, contributor, submission, object_store, settings
):
    """UAT SUBM-05: two rows with one isolate ID are both reported, even when
    the deployment allows an ID that already exists in another submission."""
    settings.ALLOW_DUPLICATE_ISOLATE_IDS = True
    authenticate(contributor)
    duplicated = (
        "isolate_id\tsample_id\tcollection_date\tfasta_file_name\tfasta_header_name\n"
        "ISO-1\tSAMPLE-1\t2024-03-05\tsequences.fa\tISO-1\n"
        "ISO-1\tSAMPLE-2\t2024-03-06\tsequences.fa\tISO-1\n"
        "ISO-2\tSAMPLE-3\t2024-03-07\tsequences.fa\tISO-2\n"
    )
    api.post(
        f"{writes}/{submission.pk}/files",
        {"file": upload("isolates.tsv", duplicated)},
        format="multipart",
    )
    api.post(
        f"{writes}/{submission.pk}/files",
        {"file": upload("sequences.fa", FASTA)},
        format="multipart",
    )

    response = api.post(f"{writes}/{submission.pk}/validate", {}, format="json")

    assert response.status_code == 200, response.data
    assert response.data["schema_errors"] == 2
    flagged = {
        row.tsv_row: row.error
        for row in Isolate.objects.filter(submission=submission, status=IsolateStatus.ERROR)
    }
    assert set(flagged) == {1, 2}
    assert flagged[1][0]["field"] == "isolate_id"
    assert "row(s) 2" in flagged[1][0]["message"]
    assert Isolate.objects.get(submission=submission, tsv_row=3).status != IsolateStatus.ERROR


@pytest.mark.critical
def test_validate_reports_a_missing_fasta_header(
    api, writes, authenticate, contributor, submission, object_store
):
    """A per-isolate failure lands in ``seq_error``, not ``error``."""
    authenticate(contributor)
    tsv = (
        "isolate_id\tsample_id\tcollection_date\tfasta_file_name\tfasta_header_name\n"
        "ISO-MISSING\tSAMPLE-9\t2024-04-09\tsequences.fa\tISO-MISSING\n"
    )
    api.post(
        f"{writes}/{submission.pk}/files",
        {"file": upload("isolates.tsv", tsv)},
        format="multipart",
    )
    api.post(
        f"{writes}/{submission.pk}/files",
        {"file": upload("sequences.fa", FASTA)},
        format="multipart",
    )

    validate = api.post(f"{writes}/{submission.pk}/validate", {}, format="json")
    assert validate.status_code == 200, validate.data
    assert validate.data["schema_errors"] == 0
    assert validate.data["validated_isolates"] == 1

    isolate = Isolate.objects.get(submission=submission)
    assert isolate.status == IsolateStatus.ERROR
    assert isolate.seq_error["seq_error"] == (
        "Header 'ISO-MISSING' not found in sequences.fa for isolate 'ISO-MISSING'"
    )
    assert isolate.seq_error["row"] == 1

    submission.refresh_from_db()
    assert submission.status == SubmissionStatus.ERROR

    status_response = api.get(f"{writes}/{submission.pk}/validate")
    assert status_response.data["sequence_errors_count"] == 1
    assert status_response.data["error_count"] == 1


# ---------------------------------------------------------------------------
# Validation status endpoint + re-validation semantics
# ---------------------------------------------------------------------------
def test_validation_status_requires_authentication(api, project, user_factory):
    # Built through the ORM: the ``submission`` fixture signs the shared client
    # in as its creator, which would make this an authenticated request.
    submission = Submission.objects.create(
        project=project, submission_name="Draft", user=user_factory("anon-target@example.org")
    )

    response = api.get(f"/projects/{project.pk}/submissions/{submission.pk}/validate")

    assert response.status_code == 401


@pytest.mark.critical
def test_validation_status_is_denied_for_viewers(
    api, authenticate, project, user_factory, writes, submission
):
    viewer = user_factory("status-viewer@example.org")
    add_project_member(project, viewer, "project-viewer")
    authenticate(viewer)

    response = api.get(f"{writes}/{submission.pk}/validate")

    assert response.status_code == 403
    assert response.data["error"] == "Permission denied"


def test_validation_status_for_a_missing_submission_is_404(api, authenticate, contributor, writes):
    authenticate(contributor)

    response = api.get(f"{writes}/{uuid.uuid4()}/validate")

    assert response.status_code == 404
    assert response.data == {"error": "Submission not found"}


def test_validation_status_on_a_fresh_draft_reports_no_isolates(
    api, authenticate, contributor, writes, submission
):
    authenticate(contributor)

    response = api.get(f"{writes}/{submission.pk}/validate")

    assert response.status_code == 200
    assert response.data["status"] == SubmissionStatus.DRAFT
    assert response.data["total_isolates"] == 0
    assert response.data["validated"] == 0
    assert response.data["validation_errors"] == []
    assert response.data["error_count"] == 0


@pytest.mark.critical
def test_validation_status_surfaces_stored_errors_as_json(
    api, authenticate, contributor, writes, submission
):
    """The legacy endpoint parsed the JSONB error column; this does the same."""
    stored = [{"row": 1, "field": "sample_id", "invalid_value": ""}]
    Isolate.objects.create(
        submission=submission,
        tsv_row=1,
        isolate_id="ISO-BAD",
        isolate_data={"isolate_id": "ISO-BAD"},
        status=IsolateStatus.ERROR,
        error=stored,
    )
    authenticate(contributor)

    response = api.get(f"{writes}/{submission.pk}/validate")

    assert response.status_code == 200
    assert response.data["validation_errors"] == [stored]
    assert response.data["schema_errors_count"] == 1
    assert response.data["error_count"] == 1


def test_revalidating_replaces_the_previous_isolates(
    api, writes, authenticate, contributor, submission, object_store, search, settings
):
    """Legacy ``DELETE isolates + re-insert``: a second run rebuilds the rows."""
    settings.ALLOW_DUPLICATE_ISOLATE_IDS = False
    authenticate(contributor)
    files = f"{writes}/{submission.pk}/files"
    api.post(files, {"file": upload("isolates.tsv", TSV)}, format="multipart")
    api.post(files, {"file": upload("sequences.fa", FASTA)}, format="multipart")

    first = api.post(f"{writes}/{submission.pk}/validate", {}, format="json")
    assert first.status_code == 200, first.data
    first_pks = set(Isolate.objects.filter(submission=submission).values_list("pk", flat=True))
    assert len(first_pks) == 2

    second = api.post(f"{writes}/{submission.pk}/validate", {}, format="json")
    assert second.status_code == 200, second.data
    assert second.data["total_isolates"] == 2
    # The first run's IDs are not duplicates of themselves.
    assert second.data["schema_errors"] == 0, second.data

    # The first run is gone, not soft-deleted: nothing filters soft-deleted
    # isolates out of the status and publish queries.
    second_pks = set(Isolate.objects.filter(submission=submission).values_list("pk", flat=True))
    assert len(second_pks) == 2
    assert second_pks.isdisjoint(first_pks), "old isolate rows must be dropped, not kept"


def test_an_all_error_tsv_queues_no_sequence_job(
    api, writes, authenticate, contributor, submission, object_store, monkeypatch
):
    """Schema errors never reach the sequence worker (legacy behaviour)."""
    from apps.submissions import tasks as submission_tasks

    queued: list[tuple] = []

    class _RecordingTask:
        @staticmethod
        def enqueue(*args, **kwargs):
            queued.append(args)

    monkeypatch.setattr(submission_tasks, "validate_sequences", _RecordingTask)

    authenticate(contributor)
    broken = (
        "isolate_id\tsample_id\tcollection_date\tfasta_file_name\tfasta_header_name\tn_isolates\n"
        "ISO-BAD\tSAMPLE-BAD\t2024-05-05\tsequences.fa\tISO-BAD\tnot-a-number\n"
    )
    files = f"{writes}/{submission.pk}/files"
    api.post(files, {"file": upload("isolates.tsv", broken)}, format="multipart")
    api.post(files, {"file": upload("sequences.fa", FASTA)}, format="multipart")

    response = api.post(f"{writes}/{submission.pk}/validate", {}, format="json")

    assert response.status_code == 200, response.data
    assert response.data["schema_errors"] == 1
    assert response.data["validated_isolates"] == 0
    assert queued == [], "a fully rejected TSV must not queue sequence work"


def test_an_empty_tsv_reports_zero_isolates(
    api, writes, authenticate, contributor, submission, object_store
):
    authenticate(contributor)
    header_only = "isolate_id\tsample_id\tcollection_date\tfasta_file_name\tfasta_header_name\n"
    files = f"{writes}/{submission.pk}/files"
    api.post(files, {"file": upload("isolates.tsv", header_only)}, format="multipart")
    api.post(files, {"file": upload("sequences.fa", FASTA)}, format="multipart")

    response = api.post(f"{writes}/{submission.pk}/validate", {}, format="json")

    assert response.status_code == 200, response.data
    assert response.data["total_isolates"] == 0
    assert response.data["schema_errors"] == 0
    assert response.data["validated_isolates"] == 0
    submission.refresh_from_db()
    assert submission.status == SubmissionStatus.ERROR


@pytest.mark.critical
def test_publish_refuses_an_unvalidated_submission(
    api, writes, authenticate, contributor, submission
):
    authenticate(contributor)

    response = api.post(f"{writes}/{submission.pk}/publish")

    assert response.status_code == 400
    assert response.data["error"].startswith("Cannot publish: 0 of 0 isolates are ready")


@pytest.mark.critical
def test_publish_is_refused_when_one_isolate_failed(
    api, writes, authenticate, contributor, submission, object_store
):
    """Readiness needs a validated status, no errors and a stored sequence."""
    authenticate(contributor)
    Isolate.objects.create(
        submission=submission,
        isolate_id="ISO-OK",
        isolate_data={"isolate_id": "ISO-OK"},
        object_id=uuid.uuid4(),
        tsv_row=1,
        status=IsolateStatus.VALIDATED,
    )
    Isolate.objects.create(
        submission=submission,
        isolate_id="ISO-BAD",
        isolate_data={"isolate_id": "ISO-BAD"},
        tsv_row=2,
        status=IsolateStatus.ERROR,
        seq_error={"row": 2, "seq_error": "not found"},
    )

    response = api.post(f"{writes}/{submission.pk}/publish")

    assert response.status_code == 400
    assert response.data["error"] == (
        "Cannot publish: 1 of 2 isolates are ready. "
        "All isolates must be validated with no errors to publish."
    )


# ---------------------------------------------------------------------------
# Downloading
# ---------------------------------------------------------------------------
@pytest.mark.critical
def test_download_isolates_requires_ids(api, authenticate, contributor):
    authenticate(contributor)

    response = api.post("/download/isolates", {}, format="json")

    assert response.status_code == 400
    assert response.data == {"error": "isolates list is required"}


@pytest.mark.critical
def test_download_isolates_only_returns_published_rows(
    api, authenticate, contributor, submission, object_store
):
    authenticate(contributor)
    isolate = Isolate.objects.create(
        submission=submission,
        isolate_id="ISO-4",
        isolate_data={"isolate_id": "ISO-4", "sample_id": "S-4"},
        tsv_row=1,
        status=IsolateStatus.VALIDATED,
    )

    response = api.post("/download/isolates", {"isolates": [str(isolate.pk)]}, format="json")

    assert response.status_code == 404
    assert response.data == {"error": "No valid isolates found"}


@pytest.mark.critical
def test_download_isolates_requires_authentication(api):
    response = api.post("/download/isolates", {"isolates": []}, format="json")

    assert response.status_code == 401


@pytest.mark.critical
def test_download_query_uses_the_search_index(api, authenticate, contributor, search):
    authenticate(contributor)
    search.search_response = {
        "hits": {
            "hits": [
                {
                    "_source": {
                        "isolate_id": "ISO-1",
                        "sample_id": "SAMPLE-1",
                        "project_id": "metadata-is-stripped",
                        "status": "published",
                    }
                }
            ]
        }
    }

    response = api.post("/download/query", {"query": {"match_all": {}}}, format="json")

    assert response.status_code == 200, response.data
    header, row = response.data["tsv_data"].strip().split("\n")
    assert header.split("\t") == ["isolate_id", "sample_id"]
    assert row.split("\t") == ["ISO-1", "SAMPLE-1"]
    # The access filter was merged into the caller's query.
    assert search.search_body["query"]["bool"]["filter"]


def test_download_query_without_results_is_a_404(api, authenticate, contributor, search):
    authenticate(contributor)

    response = api.post("/download/query", {"query": {"match_all": {}}}, format="json")

    assert response.status_code == 404
    assert response.data == {"error": "No matching isolates found"}


def test_download_query_requires_a_body(api, authenticate, contributor, search):
    authenticate(contributor)

    response = api.post("/download/query", {}, format="json")

    assert response.status_code == 400
    assert response.data == {"error": "No JSON data provided"}


def test_download_query_reports_a_missing_search_cluster(
    api, authenticate, contributor, monkeypatch
):
    authenticate(contributor)

    from apps.search.backend import SearchUnavailable

    class Broken:
        def search(self, body):  # noqa: ARG002
            raise SearchUnavailable("ELASTICSEARCH_URL is not configured")

    monkeypatch.setattr("apps.submissions.views.get_backend", lambda: Broken())

    response = api.post("/download/query", {"query": {"match_all": {}}}, format="json")

    assert response.status_code == 503
    assert response.data["error"].startswith("Download error:")


# ---------------------------------------------------------------------------
# Authorisation on the workflow routes
# ---------------------------------------------------------------------------
def test_a_system_admin_may_drive_the_whole_workflow(
    api, authenticate, system_admin, project, writes, object_store
):
    from apps.submissions.models import Submission as SubmissionModel

    authenticate(system_admin)
    created = api.post(
        f"/projects/{project.pk}/submissions",
        {"submission_name": "Admin batch"},
        format="json",
    )
    assert created.status_code == 201, created.data
    submission = SubmissionModel.objects.get(pk=created.data["submission"]["id"])

    uploaded = api.post(
        f"{writes}/{submission.pk}/files",
        {"file": upload("isolates.tsv", TSV)},
        format="multipart",
    )

    assert uploaded.status_code == 201, uploaded.data
    assert submission.user_id == system_admin.pk


@pytest.mark.critical
def test_a_stranger_cannot_open_a_submission(api, authenticate, plain_user, project, writes):
    from apps.submissions.models import Submission as SubmissionModel

    submission = SubmissionModel.objects.create(
        project=project, submission_name="Private", user=project.user
    )
    authenticate(plain_user)

    response = api.get(f"{writes}/{submission.pk}/isolates")

    assert response.status_code in {403, 404}
    assert response.status_code != 200


@pytest.mark.critical
def test_anonymous_callers_are_rejected(api, project, writes):
    response = api.get(f"{writes}/{uuid.uuid4()}/isolates")

    assert response.status_code == 401


# ---------------------------------------------------------------------------
# Activity log + the deployment contract
# ---------------------------------------------------------------------------
def test_activity_log_records_the_workflow(
    api, writes, authenticate, contributor, project, submission, object_store, search
):
    from apps.activity.models import ActivityLog

    authenticate(contributor)
    files = f"{writes}/{submission.pk}/files"
    api.post(files, {"file": upload("isolates.tsv", TSV)}, format="multipart")
    api.post(files, {"file": upload("sequences.fa", FASTA)}, format="multipart")
    api.post(f"{writes}/{submission.pk}/validate", {}, format="json")

    by_resource = {
        str(resource_id): log_type
        for resource_id, log_type in ActivityLog.objects.values_list("resource_id", "log_type")
    }

    assert by_resource[str(submission.pk)] == "submission_created"
    # The legacy app logged uploads against the project, not the submission.
    assert by_resource[str(project.pk)] == "file_uploaded"
    assert "submission_validated" in set(
        ActivityLog.objects.filter(resource_id=submission.pk).values_list("log_type", flat=True)
    )


def test_every_api_view_declares_its_permission():
    """``core.E004``/``core.E005`` in a test, so a missing declaration fails CI."""
    from apps.core.checks import check_view_access_declarations

    assert check_view_access_declarations(app_configs=None) == []
