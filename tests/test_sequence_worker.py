"""The sequence worker: FASTA parsing, single-pass staging, budget and recovery."""

from __future__ import annotations

import io
import time
import uuid
from datetime import timedelta

import pytest
from django.core.management import call_command
from django.tasks import TaskResultStatus
from django.utils import timezone
from django_tasks_db.backend import DatabaseBackend
from django_tasks_db.models import DBTaskResult

from apps.core.enums import FileType, IsolateStatus, SubmissionStatus
from apps.storage.s3 import ObjectStorageError
from apps.submissions import recovery, services
from apps.submissions.fasta import FastaRecord, find_record, iter_records, match_keys
from apps.submissions.models import Isolate, Submission, SubmissionFile
from apps.submissions.services import TIMEOUT_MESSAGE, replace_isolates, stage_sequences
from apps.submissions.tasks import validate_sequences

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# FASTA parsing
# ---------------------------------------------------------------------------
def test_records_stream_with_whitespace_dropped_and_leading_text_skipped():
    handle = io.StringIO("comment line\n>  a  first\tone \nAC GT\r\n\tTT\n>b\n\n>c\nAA\n")

    records = list(iter_records(handle))

    assert records == [
        FastaRecord(id="a", description="a  first\tone", sequence="ACGTTT"),
        FastaRecord(id="b", description="b", sequence=""),
        FastaRecord(id="c", description="c", sequence="AA"),
    ]
    assert records[2].render() == ">c\nAA"


def test_match_keys_are_the_legacy_header_rules():
    record = FastaRecord(id="ISO-1", description="ISO-1 strain A\tlab", sequence="A")

    assert match_keys(record) == {
        "ISO-1",
        "ISO-1 strain",
        "ISO-1 strain A",
        "ISO-1 strain A\tlab",
    }


def parse(content: str) -> list[FastaRecord]:
    return list(iter_records(io.StringIO(content)))


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("ISO-1", "ISO-1"),  # the id
        ("ISO-1 strain A", "ISO-1"),  # a prefix followed by a space
        ("ISO-2 x", "ISO-2"),  # a prefix followed by a tab
        ("ISO-2 x\ty", "ISO-2"),  # the whole header line
        ("ISO", None),  # not a word boundary
        ("strain", None),  # not the start
    ],
)
def test_find_record(header, expected):
    records = parse(">ISO-1 strain A\nAC\n>ISO-2 x\ty\nGT\n")

    found = find_record(records, header)

    assert (found.id if found else None) == expected


def test_the_first_matching_record_wins():
    records = parse(">dup one\nAAAA\n>dup two\nCCCC\n")

    assert find_record(records, "dup").sequence == "AAAA"


# ---------------------------------------------------------------------------
# Staging
# ---------------------------------------------------------------------------
@pytest.fixture
def submission(project, user_factory) -> Submission:
    return project.submissions.create(
        submission_name="Worker batch",
        user=user_factory("worker@example.org"),
        status=SubmissionStatus.VALIDATING,
    )


@pytest.fixture
def downloads(object_store, monkeypatch) -> list[str]:
    """Record every whole-file download the worker makes."""
    calls: list[str] = []
    original = object_store.get_object_to_file

    def counting(object_id, target):
        calls.append(str(object_id))
        original(object_id, target)

    monkeypatch.setattr("apps.storage.s3.get_object_to_file", counting)
    return calls


def upload(store, submission, filename: str, content: bytes) -> SubmissionFile:
    object_id = uuid.uuid4()
    store.objects[str(object_id)] = content
    return SubmissionFile.objects.create(
        submission=submission, filename=filename, file_type=FileType.FASTA, object_id=object_id
    )


def make_isolate(submission, row: int, *, fasta_file="seqs.fa", header=None, **data) -> Isolate:
    payload = {
        "isolate_id": f"S{row}",
        "fasta_file_name": fasta_file,
        "fasta_header_name": header if header is not None else f"ISO-{row}",
        **data,
    }
    return Isolate.objects.create(
        submission=submission,
        tsv_row=row,
        isolate_id=f"S{row}",
        isolate_data=payload,
        status=IsolateStatus.VALIDATED,
    )


def test_each_fasta_file_is_downloaded_once(submission, object_store, downloads):
    seqs = upload(object_store, submission, "seqs.fa", b">ISO-1\nAAAA\n>ISO-2\nCCCC\n>ISO-3\nGG\n")
    more = upload(object_store, submission, "more.fa", b">ISO-4 extra\nTTTT\n")
    isolates = [make_isolate(submission, row) for row in (1, 2, 3)]
    isolates.append(make_isolate(submission, 4, fasta_file="more.fa"))

    failures = stage_sequences(submission, isolates)

    assert failures == {}
    assert sorted(downloads) == sorted([str(seqs.object_id), str(more.object_id)])
    for isolate in isolates:
        isolate.refresh_from_db()
        part = SubmissionFile.objects.get(object_id=isolate.object_id)
        assert part.is_split and part.isolate_id == isolate.pk
    assert object_store.objects[str(isolates[3].object_id)] == b">ISO-4 extra\nTTTT"


def test_two_isolates_may_name_the_same_record(submission, object_store):
    upload(object_store, submission, "seqs.fa", b">ISO-1\nAAAA\n")
    first = make_isolate(submission, 1)
    second = make_isolate(submission, 2, header="ISO-1")

    assert stage_sequences(submission, [first, second]) == {}

    first.refresh_from_db()
    second.refresh_from_db()
    assert first.object_id != second.object_id


def test_staging_failures_carry_the_legacy_messages(submission, object_store):
    upload(object_store, submission, "seqs.fa", b">ISO-1\nAAAA\n>ISO-2\n\n")
    no_name = make_isolate(submission, 1, fasta_file="")
    unknown_file = make_isolate(submission, 2, fasta_file="other.fa")
    empty = make_isolate(submission, 3, header="ISO-2")
    missing = make_isolate(submission, 4, header="ISO-9")

    failures = stage_sequences(submission, [no_name, unknown_file, empty, missing])

    assert failures == {
        no_name.pk: "Missing FASTA file name in isolate data",
        unknown_file.pk: "FASTA file 'other.fa' not found in submission_files",
        empty.pk: "Empty sequence found for header: ISO-2",
        missing.pk: "Header 'ISO-9' not found in seqs.fa for isolate 'S4'",
    }


def test_an_isolate_with_a_stored_sequence_is_skipped(submission, object_store, downloads):
    upload(object_store, submission, "seqs.fa", b">ISO-1\nAAAA\n")
    isolate = make_isolate(submission, 1)
    stage_sequences(submission, [isolate])
    downloads.clear()

    assert stage_sequences(submission, [isolate]) == {}
    assert downloads == []


def test_without_splitting_the_isolate_points_at_the_upload(submission, object_store, downloads):
    seqs = upload(object_store, submission, "seqs.fa", b">ISO-1\nAAAA\n")
    isolate = make_isolate(submission, 1)

    assert stage_sequences(submission, [isolate], split_on_fasta_headers=False) == {}

    isolate.refresh_from_db()
    assert isolate.object_id == seqs.object_id
    assert downloads == []


def test_a_storage_error_on_download_fails_the_files_isolates(submission, object_store):
    seqs = upload(object_store, submission, "seqs.fa", b"")
    del object_store.objects[str(seqs.object_id)]
    isolate = make_isolate(submission, 1)

    failures = stage_sequences(submission, [isolate])

    assert failures[isolate.pk].startswith("Error loading FASTA file from storage:")


def test_a_storage_error_on_upload_fails_that_isolate(submission, object_store, monkeypatch):
    upload(object_store, submission, "seqs.fa", b">ISO-1\nAAAA\n")
    isolate = make_isolate(submission, 1)

    def broken(*args, **kwargs):
        raise ObjectStorageError("bucket is read-only")

    monkeypatch.setattr("apps.storage.s3.put_object", broken)

    failures = stage_sequences(submission, [isolate])

    assert failures == {isolate.pk: "Error saving sequence to storage: bucket is read-only"}
    isolate.refresh_from_db()
    assert isolate.object_id is None


def test_a_file_that_is_not_utf8_fails_its_isolates(submission, object_store):
    upload(object_store, submission, "seqs.fa", b">ISO-1\nAAAA\n>ISO-2\n\xff\xfe\n")
    first = make_isolate(submission, 1)
    second = make_isolate(submission, 2)

    failures = stage_sequences(submission, [first, second])

    assert set(failures) == {first.pk, second.pk}
    assert failures[second.pk].startswith("Error loading FASTA file from storage:")


def test_the_budget_stops_the_pass_and_fails_what_is_left(submission, object_store):
    upload(object_store, submission, "seqs.fa", b">ISO-1\nAAAA\n")
    upload(object_store, submission, "more.fa", b">ISO-2\nCCCC\n")
    first = make_isolate(submission, 1)
    second = make_isolate(submission, 2, fasta_file="more.fa")

    failures = stage_sequences(submission, [first, second], deadline=time.monotonic() - 1)

    assert failures == {first.pk: TIMEOUT_MESSAGE, second.pk: TIMEOUT_MESSAGE}


# ---------------------------------------------------------------------------
# The task
# ---------------------------------------------------------------------------
def test_an_unexpected_error_settles_the_submission(submission, object_store, monkeypatch):
    upload(object_store, submission, "seqs.fa", b">ISO-1\nAAAA\n")
    isolate = make_isolate(submission, 1)

    def explode(*args, **kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr("apps.submissions.tasks.stage_sequences", explode)

    result = validate_sequences.func(str(submission.pk), [str(isolate.pk)], True)

    assert result["failures"] == [
        {"isolate_id": str(isolate.pk), "seq_error": "Processing error: disk full"}
    ]
    submission.refresh_from_db()
    assert submission.status == SubmissionStatus.ERROR


def test_a_deleted_submission_is_a_no_op():
    result = validate_sequences.func(str(uuid.uuid4()), [str(uuid.uuid4())], True)

    assert result["processed"] == 0
    assert result["status"] is None


def test_a_thousand_isolates_in_one_file(submission, object_store, downloads):
    """A synthetic large submission: one download, one pass, all validated."""
    genome = "ACGT" * 2_500  # 10 kb per isolate, 10 MB in all
    body = "".join(f">ISO-{row} sample {row}\n{genome}\n" for row in range(1, 1001))
    upload(object_store, submission, "seqs.fa", body.encode())
    isolates = Isolate.objects.bulk_create(
        Isolate(
            submission=submission,
            tsv_row=row,
            isolate_id=f"S{row}",
            isolate_data={
                "isolate_id": f"S{row}",
                "fasta_file_name": "seqs.fa",
                "fasta_header_name": f"ISO-{row}",
            },
            status=IsolateStatus.VALIDATED,
        )
        for row in range(1, 1001)
    )

    started = time.monotonic()
    result = validate_sequences.func(str(submission.pk), [str(i.pk) for i in isolates], True)
    elapsed = time.monotonic() - started

    assert result["validated"] == 1000
    assert result["status"] == SubmissionStatus.VALIDATED
    assert len(downloads) == 1
    assert elapsed < 30, f"1,000 isolates took {elapsed:.1f}s"


# ---------------------------------------------------------------------------
# Re-validation
# ---------------------------------------------------------------------------
def test_revalidating_an_unsplit_run_keeps_the_uploaded_fasta(submission, object_store):
    seqs = upload(object_store, submission, "seqs.fa", b">ISO-1\nAAAA\n")
    isolate = make_isolate(submission, 1)
    stage_sequences(submission, [isolate], split_on_fasta_headers=False)

    replace_isolates(
        submission,
        rows=[{"isolate_id": "S1", "sample_id": "x"}],
        split_on_fasta_headers=True,
        schema={"type": "object", "properties": {}},
    )

    assert str(seqs.object_id) in object_store.objects
    assert SubmissionFile.objects.filter(pk=seqs.pk).exists()


def test_revalidating_a_split_run_removes_the_copies(submission, object_store):
    upload(object_store, submission, "seqs.fa", b">ISO-1\nAAAA\n")
    isolate = make_isolate(submission, 1)
    stage_sequences(submission, [isolate])
    isolate.refresh_from_db()

    replace_isolates(
        submission,
        rows=[],
        split_on_fasta_headers=False,
        schema={"type": "object", "properties": {}},
    )

    assert str(isolate.object_id) not in object_store.objects
    assert not SubmissionFile.objects.filter(object_id=isolate.object_id).exists()


def test_an_isolate_id_already_in_the_database_is_refused(
    submission, project, user_factory, settings
):
    settings.ALLOW_DUPLICATE_ISOLATE_IDS = False
    other = project.submissions.create(submission_name="Earlier", user=user_factory())
    make_isolate(other, 1)

    replace_isolates(
        submission,
        rows=[{"isolate_id": "S1"}, {"isolate_id": "S2"}],
        split_on_fasta_headers=True,
        schema={"type": "object", "properties": {}},
    )

    clash, fresh = submission.isolates.order_by("tsv_row")
    assert clash.status == IsolateStatus.ERROR
    assert clash.error[0]["message"] == "Isolate ID 'S1' already exists in the database"
    # Only the database check is under test; the sequence task then ran and
    # failed it for want of a FASTA file, which is not this check's doing.
    assert fresh.error is None


# ---------------------------------------------------------------------------
# Recovery
# ---------------------------------------------------------------------------
@pytest.fixture
def backend(settings) -> DatabaseBackend:
    """Queue through the database, as production does, instead of running inline."""
    settings.TASKS = {
        "default": {
            "BACKEND": "django_tasks_db.backend.DatabaseBackend",
            "QUEUES": ["default", "submissions", "search"],
        }
    }
    return DatabaseBackend("default", {"QUEUES": ["default", "submissions", "search"]})


def queue(backend, submission, isolates, split=True) -> DBTaskResult:
    result = backend.enqueue(
        validate_sequences, (str(submission.pk), [str(i.pk) for i in isolates], split), {}
    )
    return DBTaskResult.objects.get(pk=result.id)


def age(submission, minutes: int) -> None:
    Submission.objects.filter(pk=submission.pk).update(
        updated_at=timezone.now() - timedelta(minutes=minutes)
    )


def test_a_lost_task_is_failed_and_its_submission_requeued(submission, backend, settings):
    settings.AGARI_SEQUENCE_TASK_BUDGET = 60
    isolate = make_isolate(submission, 1)
    row = queue(backend, submission, [isolate], split=False)
    row.claim("dead-worker")
    DBTaskResult.objects.filter(pk=row.pk).update(started_at=timezone.now() - timedelta(minutes=30))
    age(submission, 30)

    report = recovery.recover()

    row.refresh_from_db()
    assert row.status == TaskResultStatus.FAILED
    assert row.exception_class_path == "apps.submissions.recovery.WorkerLost"
    assert report.failed_rows == [str(row.pk)]
    assert report.requeued == [str(submission.pk)]
    fresh = DBTaskResult.objects.exclude(pk=row.pk).get()
    assert fresh.status == TaskResultStatus.READY
    assert fresh.args_kwargs["args"] == [str(submission.pk), [str(isolate.pk)], False]


def test_a_live_task_is_left_alone(submission, backend):
    isolate = make_isolate(submission, 1)
    row = queue(backend, submission, [isolate])
    row.claim("busy-worker")
    age(submission, 30)

    report = recovery.recover()

    row.refresh_from_db()
    assert row.status == TaskResultStatus.RUNNING
    assert report.failed_rows == report.requeued == report.settled == []


def test_a_fresh_submission_is_not_touched(submission, backend):
    make_isolate(submission, 1)

    assert recovery.recover().requeued == []


def test_a_stuck_submission_without_a_task_is_requeued_split_by_default(submission, backend):
    isolate = make_isolate(submission, 1)
    age(submission, 30)

    report = recovery.recover()

    assert report.requeued == [str(submission.pk)]
    row = DBTaskResult.objects.get()
    assert row.args_kwargs["args"] == [str(submission.pk), [str(isolate.pk)], True]


def test_a_stuck_submission_with_nothing_left_to_check_is_settled(submission, backend):
    isolate = make_isolate(submission, 1)
    isolate.mark_error({"row": 1, "seq_error": "boom"}, sequence=True)
    age(submission, 30)

    report = recovery.recover()

    assert report.settled == [str(submission.pk)]
    submission.refresh_from_db()
    assert submission.status == SubmissionStatus.ERROR


def test_the_command_reports_and_dry_run_changes_nothing(submission, backend):
    make_isolate(submission, 1)
    age(submission, 30)
    out = io.StringIO()

    call_command("recover_submissions", "--dry-run", stdout=out)

    assert "Would mark 0 lost task row(s) failed" in out.getvalue()
    assert f"Would re-queue 1 stuck submission(s)\n  {submission.pk}" in out.getvalue()
    assert not DBTaskResult.objects.exists()

    out = io.StringIO()
    call_command("recover_submissions", stdout=out)

    assert "Re-queued 1 stuck submission(s)" in out.getvalue()
    assert "Settled 0 stuck submission(s)" in out.getvalue()
    assert DBTaskResult.objects.count() == 1


def test_services_exports_the_staging_entry_point():
    assert "stage_sequences" in services.__all__


def test_a_dry_run_reports_lost_rows_and_settles_nothing(submission, backend, settings):
    settings.AGARI_SEQUENCE_TASK_BUDGET = 60
    isolate = make_isolate(submission, 1)
    row = queue(backend, submission, [isolate])
    row.claim("dead-worker")
    DBTaskResult.objects.filter(pk=row.pk).update(started_at=timezone.now() - timedelta(hours=1))
    isolate.mark_error({"row": 1, "seq_error": "boom"}, sequence=True)
    age(submission, 30)

    report = recovery.recover(dry_run=True)

    assert report.failed_rows == [str(row.pk)]
    assert report.settled == [str(submission.pk)]
    row.refresh_from_db()
    submission.refresh_from_db()
    assert row.status == TaskResultStatus.RUNNING
    assert submission.status == SubmissionStatus.VALIDATING
