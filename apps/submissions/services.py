"""Submission workflows shared by the API views and the background tasks.

Everything that was inline in the legacy handlers and the splitting worker lives
here so a view is a thin wrapper: look up, branch on the request, call one of
these functions, render the response. The functions are also what the tests
exercise directly, without HTTP.
"""

from __future__ import annotations

import io
import logging
import tempfile
import time
import uuid
from collections.abc import Iterable, Sequence
from typing import Any

from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.activity.services import log_event
from apps.core.enums import (
    ActivityType,
    FileType,
    IsolateStatus,
    OrgRole,
    ProjectRole,
    SubmissionStatus,
)
from apps.organisations.models import OrganisationMembership
from apps.projects.models import Project, ProjectMembership
from apps.search import tasks as search_tasks
from apps.storage import s3
from apps.storage.keys import object_key
from apps.storage.s3 import ObjectStorageError

from .fasta import FastaRecord, iter_records, match_keys
from .models import Isolate, Submission, SubmissionFile
from .schemas import ValidationError as SchemaError
from .schemas import schema_for_project, validate_row
from .tsv import TsvParseError, tsv_to_json

logger = logging.getLogger(__name__)

__all__ = [
    "SequenceTimeout",
    "can_manage_submission",
    "delete_file",
    "file_summary",
    "get_project",
    "get_submission",
    "index_isolates",
    "is_project_member",
    "list_submissions",
    "publish_isolates",
    "purge_submission",
    "replace_isolates",
    "stage_sequences",
    "store_upload",
    "submission_detail",
    "unpublish_isolates",
    "can_edit_submission",
    "can_see_submission",
    "sees_all_drafts",
    "visible_isolates",
]

#: Statuses that still accept file uploads and deletions (legacy list, verbatim).
UPLOADABLE_STATUSES = {
    SubmissionStatus.DRAFT,
    SubmissionStatus.ERROR,
    SubmissionStatus.VALIDATING,
    SubmissionStatus.VALIDATED,
}


# ---------------------------------------------------------------------------
# Lookups and authorisation
# ---------------------------------------------------------------------------
def get_project(project_id: Any) -> Project | None:
    """Resolve a project id, tolerating the legacy non-UUID strings."""
    try:
        return Project.objects.select_related("pathogen__schema").filter(pk=project_id).first()
    except (DjangoValidationError, ValueError, TypeError):
        return None


def get_submission(project: Project, submission_id: Any) -> Submission | None:
    try:
        return (
            Submission.objects.filter(pk=submission_id, project=project)
            .select_related("project__pathogen__schema")
            .first()
        )
    except (DjangoValidationError, ValueError, TypeError):
        return None


def is_project_member(project: Project, user: Any) -> bool:
    """Whether ``user`` holds an explicit role on ``project``."""
    if not getattr(user, "is_authenticated", False):
        return False
    if getattr(user, "is_system_admin", False):
        return True
    return ProjectMembership.objects.filter(
        project=project, user=user, deleted_at__isnull=True
    ).exists()


def is_org_manager(organisation, user: Any) -> bool:
    if not getattr(user, "is_authenticated", False) or organisation is None:
        return False
    if getattr(user, "is_system_admin", False):
        return True
    return OrganisationMembership.objects.filter(
        organisation=organisation,
        user=user,
        role__in=[OrgRole.OWNER, OrgRole.ADMIN],
        deleted_at__isnull=True,
    ).exists()


def sees_all_drafts(project: Project, user: Any) -> bool:
    """Who sees every unpublished submission of ``project`` (RBAC matrix:
    "View all submissions (Draft & Published)").

    System administrators, the project's admins and its organisation's owners
    and admins. Contributors see only their own drafts and viewers none — see
    :func:`can_see_submission`.
    """
    if not getattr(user, "is_authenticated", False):
        return False
    if getattr(user, "is_system_admin", False):
        return True
    if ProjectMembership.objects.filter(
        project=project, user=user, role=ProjectRole.ADMIN, deleted_at__isnull=True
    ).exists():
        return True
    return is_org_manager(project.organisation, user)


def may_upload(project: Project, user: Any) -> bool:
    """Whether ``user`` holds ``upload_submission`` on ``project``."""
    if not getattr(user, "is_authenticated", False):
        return False
    from apps.core.rbac import PermissionEngine

    return PermissionEngine(user).check("upload_submission", project=project).granted


def owns_submission(submission: Submission, user: Any) -> bool:
    """The creator, while they may still upload to the project.

    A contributor who is downgraded to viewer stops seeing their old drafts:
    the matrix gives viewers no drafts at all.
    """
    return (
        submission.user_id is not None
        and submission.user_id == getattr(user, "pk", None)
        and may_upload(submission.project, user)
    )


def can_see_submission(submission: Submission, user: Any) -> bool:
    """Published submissions are visible to whoever may see the project's
    submissions; anything else only to :func:`sees_all_drafts` and its owner."""
    if submission.status == SubmissionStatus.PUBLISHED:
        return True
    return can_edit_submission(submission, user)


def can_edit_submission(submission: Submission, user: Any) -> bool:
    """Uploading to, validating, publishing, unpublishing, renaming or deleting
    a submission: the people who see all drafts, and the submission's owner
    (RBAC matrix: "Publish own draft submissions" / "Publish any draft
    submission")."""
    return sees_all_drafts(submission.project, user) or owns_submission(submission, user)


def visible_isolates(submission: Submission, user: Any):
    """The isolates of ``submission`` that ``user`` may read.

    The submission's owner and the people who see all drafts see every
    isolate; everybody else sees published isolates of published submissions
    only.
    """
    queryset = Isolate.objects.filter(submission_id=submission.pk)
    if can_edit_submission(submission, user):
        return queryset
    if submission.status != SubmissionStatus.PUBLISHED:
        return queryset.none()
    return queryset.filter(status=IsolateStatus.PUBLISHED)


def can_manage_submission(submission: Submission, user: Any) -> bool:
    """Who may destroy or unpublish a submission: see :func:`can_edit_submission`."""
    return can_edit_submission(submission, user)


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------
def list_submissions(project: Project, user: Any):
    """The submissions of ``project`` that ``user`` may see.

    Anything short of published (draft, validating, validated, error,
    finalised) is visible only to :func:`sees_all_drafts` and, for their own
    submissions, to contributors.
    """
    queryset = Submission.objects.for_project(project).with_counts()
    if sees_all_drafts(project, user):
        return list(queryset)
    visible = Q(status=SubmissionStatus.PUBLISHED)
    if may_upload(project, user):
        visible |= Q(user_id=getattr(user, "pk", None))
    return list(queryset.filter(visible))


def submission_detail(submission: Submission) -> dict[str, Any]:
    """One submission with the joins the legacy query performed."""
    project = submission.project
    pathogen = getattr(project, "pathogen", None)
    return {
        "submission": {
            "id": str(submission.pk),
            "project_id": str(submission.project_id),
            "submission_name": submission.submission_name,
            "status": submission.status,
            "error": submission.error,
            "user_id": str(submission.user_id) if submission.user_id else None,
            "created_at": submission.created_at,
            "updated_at": submission.updated_at,
            "project_name": project.name,
            "pathogend_id": str(pathogen.pk) if pathogen else None,
            "pathogen_name": pathogen.name if pathogen else None,
            "file_count": submission.files.count(),
        },
        "files": [file_summary(file) for file in submission.files.all().order_by("filename")],
    }


def file_summary(file: SubmissionFile) -> dict[str, Any]:
    """The file columns the legacy endpoints returned (plus the split metadata)."""
    return {
        "id": str(file.pk),
        "submission_id": str(file.submission_id),
        "isolate_id": str(file.isolate_id) if file.isolate_id else None,
        "filename": file.filename,
        "file_type": file.file_type,
        "object_id": str(file.object_id) if file.object_id else None,
        "file_size": file.file_size,
        "md5_hash": file.md5_hash,
        "is_split": file.is_split,
        "parent_file_id": str(file.parent_file_id) if file.parent_file_id else None,
        "created_at": file.created_at,
    }


# ---------------------------------------------------------------------------
# Elasticsearch (best effort: the database is the source of truth)
# ---------------------------------------------------------------------------
def index_isolates(isolates: Iterable[Isolate]) -> bool:
    """Index isolates through the search task layer.

    The legacy app used Elasticsearch as a write-through cache; if it was down,
    validation failed halfway. Here indexing is best effort and
    ``POST /search/reindex`` repairs whatever was missed, so a search outage
    cannot block an upload. Returns whether every isolate was indexed.
    """
    isolate_ids = [isolate.pk for isolate in isolates]
    if not isolate_ids:
        return True
    return search_tasks.index_isolates_now(isolate_ids) == len(isolate_ids)


def delete_isolate_documents(isolate_ids: Sequence[Any]) -> None:
    search_tasks.delete_isolate_documents_now(isolate_ids)


def delete_submission_documents(submission_id: Any) -> None:
    search_tasks.delete_submission_documents_now(submission_id)


# ---------------------------------------------------------------------------
# Object storage
# ---------------------------------------------------------------------------
def _delete_object(object_id: Any) -> None:
    if not object_id:
        return
    try:
        s3.delete_object(object_key(object_id))
    except ObjectStorageError as exc:
        logger.warning("Could not delete object %s: %s", object_id, exc)


def store_upload(submission: Submission, *, filename: str, file_type: str, uploaded_file):
    """Store one uploaded file, returning ``(record, created)``.

    ``created`` is ``False`` for the duplicate case, which the legacy endpoint
    answered with 200 and a "skipping upload" message.
    """
    md5_hash, size = s3.md5_of_file(uploaded_file)

    duplicate = SubmissionFile.objects.filter(
        submission=submission, filename=filename, md5_hash=md5_hash
    ).first()
    if duplicate is not None:
        logger.info(
            "Duplicate file upload skipped: %s (md5 %s) for submission %s",
            filename,
            md5_hash,
            submission.pk,
        )
        return duplicate, False

    object_id = uuid.uuid4()
    s3.put_object(object_id, uploaded_file, content_type="application/octet-stream")

    record = SubmissionFile.objects.create(
        submission=submission,
        filename=filename,
        file_type=file_type,
        object_id=object_id,
        file_size=size,
        md5_hash=md5_hash,
    )
    return record, True


def delete_file(file: SubmissionFile) -> None:
    _delete_object(file.object_id)
    file.delete()


def delete_storage_object(object_id: Any) -> None:
    """Public alias used by the views for isolate payloads."""
    _delete_object(object_id)


# ---------------------------------------------------------------------------
# Sequence extraction (the old splitting worker)
# ---------------------------------------------------------------------------
def _load_isolate_data(isolate: Isolate) -> dict:
    data = isolate.isolate_data or {}
    if isinstance(data, str):
        import json

        try:
            data = json.loads(data)
        except ValueError:
            data = {}
    return data or {}


def _fasta_file_record(submission: Submission, filename: str) -> SubmissionFile | None:
    return (
        SubmissionFile.objects.filter(
            submission=submission, filename=filename, file_type=FileType.FASTA
        )
        .order_by("-created_at")
        .first()
    )


class SequenceTimeout(Exception):
    """The task ran out of its wall-clock budget."""


#: Message for isolates the task did not reach before its budget ran out.
TIMEOUT_MESSAGE = "Processing timeout - sequence check took too long"


def stage_sequences(
    submission: Submission,
    isolates: Sequence[Isolate],
    *,
    split_on_fasta_headers: bool = True,
    deadline: float | None = None,
) -> dict[Any, str]:
    """Make sure every isolate has sequence data.

    Returns ``{isolate pk: error message}`` for the isolates that failed; every
    other isolate now has an ``object_id``. The rules are the legacy
    ``check_for_sequence_data`` rules:

    * an isolate whose object is already in the bucket is left alone, so a task
      that is run again only does the work that is still missing;
    * without ``split_on_fasta_headers`` the isolate points at the whole
      uploaded FASTA file;
    * otherwise its record is copied out of that file into its own
      ``isolate_sequence_<uuid>.fasta`` object.

    Each FASTA file is downloaded to a temporary file and read once, front to
    back, for all the isolates that point into it. ``deadline`` is a
    :func:`time.monotonic` value; isolates not reached by then fail with
    :data:`TIMEOUT_MESSAGE`.
    """
    failures: dict[Any, str] = {}
    by_file: dict[str, list[Isolate]] = {}
    for isolate in isolates:
        if isolate.object_id and s3.object_exists(isolate.object_id):
            continue
        fasta_file = _load_isolate_data(isolate).get("fasta_file_name", "") or ""
        if not fasta_file:
            failures[isolate.pk] = "Missing FASTA file name in isolate data"
            continue
        by_file.setdefault(fasta_file, []).append(isolate)

    files = list(by_file.items())
    for position, (fasta_file, members) in enumerate(files):
        file_record = _fasta_file_record(submission, fasta_file)
        if file_record is None or file_record.object_id is None:
            message = f"FASTA file '{fasta_file}' not found in submission_files"
            failures.update(dict.fromkeys((isolate.pk for isolate in members), message))
            continue

        if not split_on_fasta_headers:
            for isolate in members:
                isolate.object_id = file_record.object_id
                isolate.save(update_fields=["object_id", "updated_at"])
            continue

        try:
            failures.update(_split_fasta_file(submission, file_record, members, deadline=deadline))
        except SequenceTimeout as timeout:
            failures.update(timeout.args[0])
            for _name, rest in files[position + 1 :]:
                failures.update(dict.fromkeys((isolate.pk for isolate in rest), TIMEOUT_MESSAGE))
            break
    return failures


def _split_fasta_file(
    submission: Submission,
    file_record: SubmissionFile,
    isolates: Sequence[Isolate],
    *,
    deadline: float | None,
) -> dict[Any, str]:
    """One pass over one FASTA file, storing the record each isolate names."""
    fasta_file = file_record.filename
    wanted: dict[str, list[Isolate]] = {}
    for isolate in isolates:
        header = _load_isolate_data(isolate).get("fasta_header_name", "") or ""
        wanted.setdefault(str(header), []).append(isolate)

    failures: dict[Any, str] = {}

    def fail_remaining(message: str) -> None:
        for members in wanted.values():
            failures.update(dict.fromkeys((isolate.pk for isolate in members), message))
        wanted.clear()

    with tempfile.TemporaryFile() as raw:
        try:
            s3.get_object_to_file(file_record.object_id, raw)
        except ObjectStorageError as exc:
            fail_remaining(f"Error loading FASTA file from storage: {exc}")
            return failures
        raw.seek(0)
        text = io.TextIOWrapper(raw, encoding="utf-8", newline=None)
        try:
            for record in iter_records(text):
                if deadline is not None and time.monotonic() > deadline:
                    fail_remaining(TIMEOUT_MESSAGE)
                    raise SequenceTimeout(failures)
                for header in match_keys(record) & wanted.keys():
                    for isolate in wanted.pop(header):
                        message = _store_record(record, header, submission, isolate, file_record)
                        if message:
                            failures[isolate.pk] = message
                if not wanted:
                    break
        except UnicodeDecodeError as exc:
            fail_remaining(f"Error loading FASTA file from storage: {exc}")
        finally:
            text.detach()

    for header, members in wanted.items():
        for isolate in members:
            sample_id = _load_isolate_data(isolate).get("isolate_id", "") or isolate.isolate_id
            failures[isolate.pk] = (
                f"Header '{header}' not found in {fasta_file} for isolate '{sample_id}'"
            )
    return failures


def _store_record(
    record: FastaRecord,
    header: str,
    submission: Submission,
    isolate: Isolate,
    parent_file: SubmissionFile,
) -> str | None:
    """Store one record as the isolate's sequence; return an error message or ``None``."""
    if not record.sequence:
        return f"Empty sequence found for header: {header}"

    payload = record.render().encode("utf-8")
    object_id = uuid.uuid4()
    try:
        s3.put_object(object_id, payload, content_type="text/plain")
    except ObjectStorageError as exc:
        return f"Error saving sequence to storage: {exc}"

    with transaction.atomic():
        SubmissionFile.objects.create(
            submission=submission,
            isolate=isolate,
            filename=f"isolate_sequence_{object_id}.fasta",
            file_type=FileType.FASTA,
            object_id=object_id,
            file_size=len(payload),
            is_split=True,
            parent_file=parent_file,
        )
        isolate.object_id = object_id
        isolate.save(update_fields=["object_id", "updated_at"])
    return None


# ---------------------------------------------------------------------------
# Validation of one submission
# ---------------------------------------------------------------------------
def replace_isolates(
    submission: Submission,
    *,
    rows: list[dict[str, Any]],
    split_on_fasta_headers: bool,
    schema: dict,
) -> dict[str, Any]:
    """Rebuild the isolate set of a submission from parsed TSV rows.

    Mirrors the legacy order of operations: drop the previous isolates from the
    index and the bucket, insert the new rows, validate them against the schema,
    index the valid ones, then decide the submission status.
    """
    submission_id = submission.pk

    previous = list(Isolate.objects.filter(submission_id=submission_id).only("id", "object_id"))
    delete_isolate_documents([isolate.pk for isolate in previous])
    # Only the per-isolate copies are removed. Whether the previous run split
    # the FASTA is read from the stored file rows, not from this request: an
    # isolate of an unsplit run points at the uploaded FASTA itself, which must
    # survive a re-validation.
    copies = SubmissionFile.objects.filter(
        submission_id=submission_id,
        is_split=True,
        object_id__in=[isolate.object_id for isolate in previous if isolate.object_id],
    )
    for copy in copies:
        _delete_object(copy.object_id)
    copies.delete()
    Isolate.objects.filter(submission_id=submission_id).delete()

    rows_by_id: dict[str, list[int]] = {}
    for index, row in enumerate(rows):
        isolate_id = str(row.get("isolate_id") or "").strip()
        if isolate_id:
            rows_by_id.setdefault(isolate_id, []).append(index + 1)

    existing: set[str] = set()
    if not settings.ALLOW_DUPLICATE_ISOLATE_IDS and rows_by_id:
        existing = set(
            Isolate.objects.filter(isolate_id__in=list(rows_by_id)).values_list(
                "isolate_id", flat=True
            )
        )

    created: list[Isolate] = []
    to_index: list[Isolate] = []
    for index, row in enumerate(rows):
        tsv_row = index + 1
        isolate_id = str(row.get("isolate_id") or "").strip()
        problems: list[dict[str, Any]] = []
        same_file = rows_by_id.get(isolate_id, [])
        if isolate_id and len(same_file) > 1:
            # Always an error: two rows of one TSV cannot describe the same
            # isolate (UAT SUBM-05).
            others = ", ".join(str(n) for n in same_file if n != tsv_row)
            problems.append(
                _row_error(
                    tsv_row,
                    isolate_id,
                    f"Duplicate isolate ID '{isolate_id}': it also appears on row(s) {others}.",
                )
            )
        elif isolate_id in existing:
            problems.append(
                _row_error(
                    tsv_row, isolate_id, f"Isolate ID '{isolate_id}' already exists in the database"
                )
            )
            logger.info("Duplicate isolate_id found: %s (row %s)", isolate_id, tsv_row)

        _is_valid, errors = validate_row(row, tsv_row, schema)
        errors = problems + (errors or [])
        isolate = Isolate(
            submission=submission,
            isolate_data=row,
            tsv_row=tsv_row,
            isolate_id=isolate_id,
            error=errors or None,
            status=IsolateStatus.ERROR if errors else IsolateStatus.VALIDATED,
        )
        created.append(isolate)
        if not errors:
            to_index.append(isolate)
    Isolate.objects.bulk_create(created, batch_size=500)

    if to_index:
        index_isolates(to_index)

    schema_errors = [isolate for isolate in created if isolate.status == IsolateStatus.ERROR]
    validated = [isolate for isolate in created if isolate.status == IsolateStatus.VALIDATED]

    if schema_errors:
        submission.status = SubmissionStatus.ERROR
    elif validated:
        submission.status = SubmissionStatus.VALIDATING
    else:
        submission.status = SubmissionStatus.ERROR
    submission.save(update_fields=["status", "updated_at"])

    if validated:
        from .tasks import validate_sequences

        validate_sequences.enqueue(
            str(submission_id),
            [str(isolate.pk) for isolate in validated],
            split_on_fasta_headers,
        )
        logger.info(
            "Queued sequence validation for submission %s (%s isolates)",
            submission_id,
            len(validated),
        )

    payload = {
        "total_isolates": len(created),
        "schema_errors": len(schema_errors),
        "validated_isolates": len(validated),
        "validation_errors": [isolate.error for isolate in schema_errors],
    }
    log_event(
        ActivityType.SUBMISSION_VALIDATED,
        submission_id,
        {
            "total_isolates": len(created),
            "schema_errors": len(schema_errors),
            "validated_isolates": len(created) - len(schema_errors),
        },
    )
    return payload


def _row_error(row: int, isolate_id: str, message: str) -> dict[str, Any]:
    """A validation error shaped like :func:`schemas.validate_row`'s, so the
    Errors tab and the downloadable error log show it alongside the rest."""
    return {
        "row": row,
        "field": "isolate_id",
        "invalid_value": isolate_id,
        "x-hint": "Each isolate ID may appear only once.",
        "message": message,
        "description": "",
    }


def parse_tsv(submission: Submission, content: str) -> list[dict[str, Any]]:
    """Parse TSV text against the project's pathogen schema."""
    try:
        schema = schema_for_project(submission.project)
    except SchemaError as exc:
        raise TsvParseError(str(exc)) from exc
    return tsv_to_json(content, schema)


# ---------------------------------------------------------------------------
# Publish / unpublish
# ---------------------------------------------------------------------------
_PUBLISH_READY = {
    "status": IsolateStatus.VALIDATED,
    "error__isnull": True,
    "seq_error__isnull": True,
    "object_id__isnull": False,
}


def publish_readiness(submission: Submission) -> tuple[int, int]:
    """``(ready, total)`` for the publish guard."""
    isolates = Isolate.objects.filter(submission_id=submission.pk)
    total = isolates.count()
    ready = isolates.filter(**_PUBLISH_READY).count()
    return ready, total


def publish_isolates(submission: Submission, user: Any = None) -> int:
    isolates = Isolate.objects.filter(submission_id=submission.pk, **_PUBLISH_READY)
    count = isolates.count()
    with transaction.atomic():
        isolates.update(status=IsolateStatus.PUBLISHED, updated_at=timezone.now())
        submission.status = SubmissionStatus.PUBLISHED
        submission.save(update_fields=["status", "updated_at"])

    index_isolates(
        Isolate.objects.filter(
            submission_id=submission.pk, status=IsolateStatus.PUBLISHED
        ).select_related("submission__project")
    )
    _log_submission_event(
        ActivityType.SUBMISSION_PUBLISHED, submission, user, {"sample_count": count}
    )
    return count


def unpublish_isolates(submission: Submission, user: Any = None) -> int:
    reverted = Isolate.objects.filter(submission_id=submission.pk, status=IsolateStatus.PUBLISHED)
    count = reverted.count()
    with transaction.atomic():
        reverted.update(status=IsolateStatus.VALIDATED, updated_at=timezone.now())
        submission.status = SubmissionStatus.VALIDATED
        submission.save(update_fields=["status", "updated_at"])

    index_isolates(
        Isolate.objects.filter(
            submission_id=submission.pk, status=IsolateStatus.VALIDATED
        ).select_related("submission__project")
    )
    _log_submission_event(
        ActivityType.SUBMISSION_UNPUBLISHED, submission, user, {"sample_count": count}
    )
    return count


def _log_submission_event(log_type: str, submission: Submission, user, extra: dict) -> None:
    """Record a submission event twice: on the submission (its detail page) and
    on its project (the project activity log), with the acting user."""
    payload = {
        "submission_id": submission.pk,
        "submission_name": submission.submission_name,
        **extra,
    }
    log_event(log_type, submission.pk, payload, user=user)
    log_event(log_type, submission.project_id, payload, user=user)


# ---------------------------------------------------------------------------
# Deletion
# ---------------------------------------------------------------------------
def purge_submission(submission: Submission) -> None:
    """Hard delete, exactly as the legacy ``DELETE`` handler did."""
    submission_id = submission.pk
    object_ids = list(
        SubmissionFile.objects.filter(submission_id=submission_id).values_list(
            "object_id", flat=True
        )
    )
    isolate_object_ids = list(
        Isolate.objects.filter(submission_id=submission_id)
        .exclude(object_id__isnull=True)
        .values_list("object_id", flat=True)
    )

    delete_submission_documents(submission_id)

    with transaction.atomic():
        Isolate.objects.filter(submission_id=submission_id).delete()
        SubmissionFile.objects.filter(submission_id=submission_id).delete()
        Submission.objects.filter(pk=submission_id).delete()

    for object_id in {*object_ids, *isolate_object_ids}:
        _delete_object(object_id)
