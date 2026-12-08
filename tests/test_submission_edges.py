"""Edge cases of the submission endpoints: missing objects, refusals, storage
failures, and the TSV download helpers. The happy path is
``test_submissions_workflow.py``."""

from __future__ import annotations

import uuid

import pytest

from apps.core.enums import FileType, IsolateStatus, SubmissionStatus
from apps.storage.s3 import ObjectStorageError
from apps.submissions import views
from apps.submissions.models import Isolate, Submission, SubmissionFile
from tests.conftest import add_project_member
from tests.test_submissions_workflow import (  # noqa: F401 - fixtures
    FASTA,
    TSV,
    base,
    contributor,
    project,
    submission,
    upload,
    writes,
)

pytestmark = pytest.mark.django_db

NOWHERE = uuid.uuid4()


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "submissions2"),
        ("post", "submissions2"),
        ("get", "submissions2/{s}"),
        ("put", "submissions2/{s}"),
        ("delete", "submissions2/{s}"),
        ("get", "submissions/{s}/isolates"),
        ("get", "submissions/{s}/isolates/{s}"),
        ("post", "submissions/{s}/upload2"),
        ("delete", "submissions/{s}/files2/{s}"),
        ("post", "submissions/{s}/overwrite"),
        ("post", "submissions/{s}/validate2"),
        ("get", "submissions/{s}/validate2"),
        ("post", "submissions/{s}/publish2"),
        ("post", "submissions/{s}/unpublish2"),
    ],
)
def test_a_missing_project_or_submission_is_404(api, authenticate, system_admin, method, path):
    """A system admin passes every permission check, so the views themselves
    must answer for objects that do not exist."""
    authenticate(system_admin)
    url = f"/projects/{NOWHERE}/" + path.format(s=uuid.uuid4())
    body = {"submission_name": "x"} if method in ("post", "put") else None

    response = getattr(api, method)(url, body, format="json")

    assert response.status_code == 404, response.data


def test_creating_a_submission_needs_a_body_and_a_name(api, authenticate, contributor, base):
    authenticate(contributor)

    assert api.post(base, {}, format="json").data == {"error": "No JSON data provided"}
    assert api.post(base, {"x": 1}, format="json").data == {"error": "submission_name is required"}


def test_renaming_needs_a_name(api, authenticate, contributor, base, submission):
    authenticate(contributor)

    response = api.put(f"{base}/{submission.pk}", {}, format="json")

    assert response.status_code == 400


def test_a_colleague_cannot_delete_or_unpublish_your_submission(
    api,
    authenticate,
    project,
    base,
    writes,
    submission,
    user_factory,
):
    colleague = user_factory("colleague@example.org")
    add_project_member(project, colleague, "project-contributor")
    Submission.objects.filter(pk=submission.pk).update(status=SubmissionStatus.PUBLISHED)
    authenticate(colleague)

    assert api.delete(f"{base}/{submission.pk}").status_code == 404
    assert api.post(f"{writes}/{submission.pk}/unpublish2").status_code == 404
    assert Submission.objects.filter(pk=submission.pk).exists()


def test_an_upload_the_store_refuses_is_a_500(
    api,
    authenticate,
    contributor,
    writes,
    submission,
    monkeypatch,
):
    def refuse(*args, **kwargs):
        raise ObjectStorageError("bucket gone")

    monkeypatch.setattr("apps.submissions.services.store_upload", refuse)
    authenticate(contributor)

    response = api.post(
        f"{writes}/{submission.pk}/upload2", {"file": upload("a.tsv", TSV)}, format="multipart"
    )

    assert response.status_code == 500
    assert response.data == {"error": "Upload failed: bucket gone"}


def test_deleting_files(
    api,
    authenticate,
    contributor,
    writes,
    submission,
    object_store,
    monkeypatch,
):
    authenticate(contributor)
    files = f"{writes}/{submission.pk}/files2"
    nameless = SubmissionFile.objects.create(
        submission=submission, filename="empty.tsv", file_type=FileType.TSV
    )

    assert api.delete(f"{files}/{uuid.uuid4()}").status_code == 404
    assert api.delete(f"{files}/{nameless.pk}").status_code == 200, "no object to check"

    stored = SubmissionFile.objects.create(
        submission=submission, filename="a.fa", file_type=FileType.FASTA, object_id=uuid.uuid4()
    )

    def refuse(file):
        raise ObjectStorageError("store down")

    monkeypatch.setattr("apps.submissions.services.delete_file", refuse)
    response = api.delete(f"{files}/{stored.pk}")
    assert response.status_code == 500
    assert "store down" in response.data["error"]

    Submission.objects.filter(pk=submission.pk).update(status=SubmissionStatus.PUBLISHED)
    response = api.delete(f"{files}/{stored.pk}")
    assert response.status_code in (400, 404)


def test_overwrite_only_logs(api, authenticate, contributor, writes, submission):
    from apps.activity.models import ActivityLog

    authenticate(contributor)

    response = api.post(f"{writes}/{submission.pk}/overwrite")

    assert response.data == {"message": "Project overwrite successful"}
    assert ActivityLog.objects.filter(log_type="project_overwrite").exists()


# ---------------------------------------------------------------------------
# validate2 failures
# ---------------------------------------------------------------------------
def _tsv_record(submission, object_id=None) -> SubmissionFile:
    return SubmissionFile.objects.create(
        submission=submission, filename="i.tsv", file_type=FileType.TSV, object_id=object_id
    )


def _validate(api, writes, submission):
    response = api.post(f"{writes}/{submission.pk}/validate2", {}, format="json")
    submission.refresh_from_db()
    return response


def test_validate_requires_a_fasta_when_configured(
    api,
    authenticate,
    contributor,
    writes,
    submission,
    settings,
):
    settings.REQUIRE_FASTA_FILE = True
    _tsv_record(submission, uuid.uuid4())
    authenticate(contributor)

    response = _validate(api, writes, submission)

    assert response.data["validation_errors"] == ["At least 1 FASTA file required, found 0"]


def test_validate_reports_a_tsv_without_an_object(
    api,
    authenticate,
    contributor,
    writes,
    submission,
):
    _tsv_record(submission)
    authenticate(contributor)

    assert _validate(api, writes, submission).data["validation_errors"] == [
        "TSV file i.tsv has no object"
    ]


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (None, "not found"),  # missing from the store
        (b"\xff\xfe\x00", "codec can't decode"),
        (b"\n\n", "file is empty"),
    ],
)
def test_validate_reports_an_unreadable_tsv(
    api,
    authenticate,
    contributor,
    writes,
    submission,
    object_store,
    content,
    message,
):
    key = uuid.uuid4()
    if content is not None:
        object_store.objects[str(key)] = content
    _tsv_record(submission, key)
    authenticate(contributor)

    response = _validate(api, writes, submission)

    assert response.status_code == 500
    assert message in response.data["error"]
    assert submission.status == SubmissionStatus.ERROR


def test_an_unexpected_validation_failure_leaves_the_submission_in_error(
    api,
    authenticate,
    contributor,
    writes,
    submission,
    object_store,
    monkeypatch,
):
    key = uuid.uuid4()
    object_store.objects[str(key)] = TSV.encode()
    _tsv_record(submission, key)

    def explode(*args, **kwargs):
        raise RuntimeError("database fell over")

    monkeypatch.setattr("apps.submissions.services.replace_isolates", explode)
    authenticate(contributor)

    response = _validate(api, writes, submission)

    assert response.status_code == 500
    assert submission.status == SubmissionStatus.ERROR, "never stuck in validating"


# ---------------------------------------------------------------------------
# downloads
# ---------------------------------------------------------------------------
def test_download_query_refuses_what_search_refuses(api, authenticate, contributor):
    authenticate(contributor)

    assert api.post("/download/query", {}, format="json").status_code == 400
    response = api.post(
        "/download/query", {"aggs": {"a": {"global": {}}}, "size": 0}, format="json"
    )
    assert response.status_code == 400


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, ""),
        (["a", "b"], "a, b"),
        (("x",), "x"),
        (True, "true"),
        (False, "false"),
        (3, "3"),
    ],
)
def test_tsv_cells(value, expected):
    assert views._cell(value) == expected


def test_tsv_helpers():
    assert views._build_tsv([]) == ""
    assert views._build_tsv([{"b": 1, "a": 2}, {"c": 3}], columns=["a", "z"]) == (
        "a\tb\tc\n2\t1\t\n\t\t3"
    )
    assert views._as_json('{"a": 1}') == {"a": 1}
    assert views._as_json("not json") == "not json"
    assert views._as_json({"a": 1}) == {"a": 1}


def test_isolate_detail_404s_for_an_isolate_of_another_submission(
    api,
    authenticate,
    contributor,
    writes,
    submission,
    project,
):
    other = Submission.objects.create(project=project, submission_name="other")
    isolate = Isolate.objects.create(
        submission=other, tsv_row=1, isolate_id="X", isolate_data={}, status=IsolateStatus.VALIDATED
    )
    authenticate(contributor)

    response = api.get(f"{writes}/{submission.pk}/isolates/{isolate.pk}")

    assert response.status_code == 404
