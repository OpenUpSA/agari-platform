"""Submissions, isolates and uploaded files.

Follows the legacy schema in ``agari-folio/migrations/v1.sql`` closely, with two
structural changes:

* ``submissions.project_id`` / ``isolates.submission_id`` /
  ``submission_files.submission_id`` are real foreign keys here (they already
  were in Postgres) but ``user_id`` is a real FK as well instead of a bare UUID.
* ``submissions.status`` and ``isolates.status`` are ``TextChoices`` rather than
  free-text columns, so the workflow states are visible in the admin and
  checkable in code.

``isolate_data`` holds the parsed TSV row, ``error`` the validation error for a
whole submission and ``seq_error`` the sequence check error for one isolate.
They stay ``JSONField``s: the shape comes from the pathogen schema, which is
user-defined.
"""

from __future__ import annotations

import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.enums import FileType, IsolateStatus, SubmissionStatus
from apps.core.models import BaseModel, SoftDeleteQuerySet, TimeStampedModel, UUIDModel
from apps.storage.keys import object_key


class SubmissionQuerySet(models.QuerySet):
    def with_counts(self):
        return self.annotate(
            isolate_count=models.Count(
                "isolates", filter=models.Q(isolates__deleted_at__isnull=True), distinct=True
            ),
            file_count=models.Count("files", distinct=True),
        )

    def for_project(self, project):
        return self.filter(project=project)


class Submission(UUIDModel, TimeStampedModel):
    project = models.ForeignKey(
        "projects.Project",
        on_delete=models.CASCADE,
        related_name="submissions",
    )
    submission_name = models.CharField(max_length=255)
    status = models.CharField(
        max_length=50, choices=SubmissionStatus.choices, default=SubmissionStatus.DRAFT
    )
    #: ``{"error": "...", "row": 12}`` or a list of per-row errors, as before.
    error = models.JSONField(null=True, blank=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="submissions",
    )

    objects = SubmissionQuerySet.as_manager()

    class Meta:
        verbose_name = _("submission")
        verbose_name_plural = _("submissions")
        ordering = ("-created_at",)
        indexes = [
            models.Index(fields=["project"], name="submission_project_idx"),
            models.Index(fields=["status"], name="submission_status_idx"),
        ]

    def __str__(self) -> str:
        return self.submission_name

    @property
    def is_editable(self) -> bool:
        """Only drafts that are not mid-validation accept new files."""
        return self.status in {SubmissionStatus.DRAFT, SubmissionStatus.VALIDATED}

    @property
    def is_published(self) -> bool:
        return self.status == SubmissionStatus.PUBLISHED

    def recompute_status(self) -> str:
        """All-or-nothing status derived from the isolates, as the worker did.

        ``validated`` when every live isolate validated, ``error`` when any
        failed, ``draft`` when there is nothing to validate yet. Published
        submissions keep their status.
        """
        if self.status == SubmissionStatus.PUBLISHED:
            return self.status

        statuses = set(
            self.isolates.filter(deleted_at__isnull=True).values_list("status", flat=True)
        )
        if not statuses:
            new_status = SubmissionStatus.DRAFT
        elif statuses == {IsolateStatus.VALIDATED}:
            new_status = SubmissionStatus.VALIDATED
        elif IsolateStatus.ERROR in statuses:
            new_status = SubmissionStatus.ERROR
        else:
            new_status = SubmissionStatus.VALIDATING

        if new_status != self.status:
            self.status = new_status
            self.save(update_fields=["status", "updated_at"])
        return new_status


class IsolateQuerySet(SoftDeleteQuerySet):
    def alive(self):
        return self.filter(deleted_at__isnull=True)

    def with_errors(self):
        return self.exclude(models.Q(error__isnull=True) & models.Q(seq_error__isnull=True))


class Isolate(BaseModel):
    """One row of an uploaded TSV, plus its sequence-check result."""

    submission = models.ForeignKey(Submission, on_delete=models.CASCADE, related_name="isolates")
    #: Object key (MinIO/S3) of the per-isolate data, when one was written.
    object_id = models.UUIDField(null=True, blank=True)
    #: The parsed TSV row: ``{"<schema field>": <value>}``.
    isolate_data = models.JSONField(null=True, blank=True)
    #: 1-based row number in the source file, as reported to the user.
    tsv_row = models.IntegerField(null=True, blank=True)
    error = models.JSONField(null=True, blank=True)
    status = models.CharField(
        max_length=50, choices=IsolateStatus.choices, default=IsolateStatus.PENDING
    )
    #: Sequence validation result: missing/extra/duplicate ids, bad bases, ...
    seq_error = models.JSONField(null=True, blank=True)
    #: Free-text identifier supplied in the TSV (``isolate_id`` column).
    isolate_id = models.CharField(max_length=255, blank=True, default="")

    objects = IsolateQuerySet.as_manager()

    class Meta:
        verbose_name = _("isolate")
        verbose_name_plural = _("isolates")
        ordering = ("tsv_row", "created_at")
        indexes = [
            models.Index(fields=["submission"], name="isolate_submission_idx"),
            models.Index(fields=["isolate_id"], name="isolate_isolate_id_idx"),
            models.Index(fields=["object_id"], name="isolate_object_id_idx"),
        ]

    def __str__(self) -> str:
        return self.isolate_id or str(self.pk)

    @property
    def has_sequence_data(self) -> bool:
        return self.files.filter(file_type=FileType.FASTA).exists()

    def mark_validated(self) -> None:
        self.status = IsolateStatus.VALIDATED
        self.error = None
        self.seq_error = None
        self.save(update_fields=["status", "error", "seq_error", "updated_at"])

    def mark_error(self, error: dict, *, sequence: bool = False) -> None:
        """Record a failure. ``sequence`` picks the column, not the status."""
        if sequence:
            self.seq_error = error
        else:
            self.error = error
        self.status = IsolateStatus.ERROR
        self.save(update_fields=["status", "error", "seq_error", "updated_at"])


class SubmissionFile(UUIDModel):
    """An uploaded TSV or FASTA object in the bucket.

    ``parent_file_id`` links a split FASTA part back to the file it was cut from
    (the legacy worker's ``is_split`` flag), which is what makes
    ``DELETE /projects/<p>/submissions/<s>/files2/<file_id>`` able to remove a
    whole split set at once.
    """

    submission = models.ForeignKey(Submission, on_delete=models.CASCADE, related_name="files")
    isolate = models.ForeignKey(
        Isolate, null=True, blank=True, on_delete=models.SET_NULL, related_name="files"
    )
    filename = models.CharField(max_length=255)
    file_type = models.CharField(max_length=50, choices=FileType.choices)
    object_id = models.UUIDField(null=True, blank=True)
    file_size = models.BigIntegerField(null=True, blank=True)
    md5_hash = models.CharField(max_length=32, blank=True, default="")
    is_split = models.BooleanField(default=False)
    parent_file = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL, related_name="parts"
    )
    created_at = models.DateTimeField(default=timezone.now, editable=False, db_index=True)

    class Meta:
        verbose_name = _("submission file")
        verbose_name_plural = _("submission files")
        ordering = ("filename",)
        indexes = [
            models.Index(fields=["submission"], name="subfile_submission_idx"),
            models.Index(fields=["file_type"], name="subfile_type_idx"),
            models.Index(fields=["object_id"], name="subfile_object_idx"),
        ]

    def __str__(self) -> str:
        return self.filename

    @property
    def object_key(self) -> str:
        """Bucket key of the object.

        Flat, exactly like the legacy app: the key *is* the UUID. Keeping the
        layout identical means an existing MinIO bucket can be copied into any
        other S3-compatible store without rewriting a single row.
        """
        return object_key(self.object_id)

    def new_object_id(self) -> uuid.UUID:
        """Allocate the object id before the object is written to the bucket."""
        if self.object_id is None:
            self.object_id = uuid.uuid4()
        return self.object_id
