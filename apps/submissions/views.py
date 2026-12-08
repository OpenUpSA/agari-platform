"""Submission, isolate, file, validation, publish and download endpoints.

Every path, status code and message string is fixed, because the React client
renders these strings directly and branches on the status codes.

Two things are worth knowing before reading on:

* ``submissions2`` is the live namespace. The older ``/submissions/`` paths exist
  for a subset of routes (isolates, upload, validate, publish), which is why the
  URL patterns mix the two spellings. Do not "tidy" them up — the client calls
  both.
* a missing submission is reported as 404 even when the real reason is a
  permission denial, so the API never leaks which submissions exist.
"""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from rest_framework import status
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.activity.services import log_event
from apps.core.drf import AgariPermissionMixin
from apps.core.enums import ActivityType, FileType, IsolateStatus, Privacy
from apps.core.rbac import accessible_project_ids
from apps.pathogens.models import column_order
from apps.projects.models import Project
from apps.search.backend import SearchUnavailable, get_backend
from apps.storage import s3
from apps.storage.keys import object_key
from apps.storage.s3 import ObjectStorageError

from . import services
from .models import Isolate, Submission, SubmissionFile
from .schemas import schema_for_project
from .serializers import IsolateSerializer, SubmissionFileSerializer, SubmissionSerializer
from .tsv import TsvParseError

logger = logging.getLogger(__name__)

__all__ = [
    "DownloadIsolatesView",
    "DownloadQueryView",
    "ProjectSubmissionDetailView",
    "ProjectSubmissionFileView",
    "ProjectSubmissionIsolateDetailView",
    "ProjectSubmissionIsolateListView",
    "ProjectSubmissionListView",
    "ProjectSubmissionOverwriteView",
    "ProjectSubmissionPublishView",
    "ProjectSubmissionUnpublishView",
    "ProjectSubmissionUploadView",
    "ProjectSubmissionValidateView",
]

#: Metadata keys our search documents add on top of the isolate columns. They are
#: not sample data, so ``/download/query`` leaves them out of the TSV header.
_DOCUMENT_METADATA = frozenset(
    {
        "id",
        "submission_id",
        "object_id",
        "tsv_row",
        "status",
        "error",
        "seq_error",
        "created_at",
        "updated_at",
        "deleted_at",
        "project_id",
        "project_name",
        "visibility",
        "pathogen_id",
        "pathogen_name",
    }
)


def _json_body(request: Request) -> dict[str, Any]:
    data = request.data
    if isinstance(data, dict):
        return data
    return {}


class ProjectScopedView(AgariPermissionMixin, APIView):
    """Resolves the project from the URL so the RBAC engine can be asked about it."""

    parser_classes = (JSONParser,)

    def get_permission_object(self):
        return services.get_project(self.kwargs.get("project_id"))

    def get_project(self):
        return services.get_project(self.kwargs.get("project_id"))

    def get_submission(self, project) -> Submission | None:
        """The submission named in the URL, or ``None`` when the caller may not
        reach it: reads need :func:`services.can_see_submission`, writes
        :func:`services.can_edit_submission`. Hidden and missing look the same
        (404), so a submission's existence is not disclosed either."""
        submission = services.get_submission(project, self.kwargs.get("submission_id"))
        if submission is None:
            return None
        user = self.request.user
        if self.request.method in ("GET", "HEAD", "OPTIONS"):
            allowed = services.can_see_submission(submission, user)
        else:
            allowed = services.can_edit_submission(submission, user)
        return submission if allowed else None


# ---------------------------------------------------------------------------
# /projects/<project_id>/submissions2
# ---------------------------------------------------------------------------
class ProjectSubmissionListView(ProjectScopedView):
    """``GET`` (list) and ``POST`` (create) on ``/projects/<project_id>/submissions2``."""

    agari_permissions = {
        "GET": "view_project_submissions",
        "POST": "upload_submission",
    }

    def get(self, request: Request, project_id: str) -> Response:
        project = self.get_project()
        if project is None:
            return Response({"error": "Project not found"}, status=status.HTTP_404_NOT_FOUND)

        try:
            submissions = services.list_submissions(project, request.user)
            return Response(
                {
                    "project_id": str(project.pk),
                    "submissions": SubmissionSerializer(submissions, many=True).data,
                    "total": len(submissions),
                }
            )
        except Exception as exc:  # noqa: BLE001 - legacy 500 contract
            logger.exception("Error listing submissions for project %s", project_id)
            return Response(
                {"error": f"Failed to list submissions: {exc}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    def post(self, request: Request, project_id: str) -> Response:
        project = self.get_project()
        if project is None:
            return Response({"error": "Project not found"}, status=status.HTTP_404_NOT_FOUND)

        data = _json_body(request)
        if not data:
            return Response({"error": "No JSON data provided"}, status=status.HTTP_400_BAD_REQUEST)
        submission_name = data.get("submission_name")
        if not submission_name:
            return Response(
                {"error": "submission_name is required"}, status=status.HTTP_400_BAD_REQUEST
            )
        if not getattr(request.user, "pk", None):
            return Response({"error": "user_id is required"}, status=status.HTTP_400_BAD_REQUEST)

        try:
            submission = Submission.objects.create(
                project=project,
                submission_name=submission_name,
                user=request.user,
            )
            log_event(
                ActivityType.SUBMISSION_CREATED,
                submission.pk,
                # The legacy payload used the misspelled key `sumbission`; the
                # frontend reads it, so it stays.
                {"sumbission": services.submission_detail(submission)["submission"]},
                user=request.user,
            )
            return Response(
                {
                    "message": "Submission created successfully",
                    "submission": SubmissionSerializer(submission).data,
                },
                status=status.HTTP_201_CREATED,
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("Error creating submission in project %s", project_id)
            return Response(
                {"error": f"Failed to create submission: {exc}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


class ProjectSubmissionDetailView(ProjectScopedView):
    """``GET``/``PUT``/``DELETE`` on ``/projects/<project_id>/submissions2/<id>``."""

    agari_permissions = {
        "GET": "view_project_submissions",
        "PUT": "upload_submission",
        "DELETE": "upload_submission",
    }

    def _lookup(self, request: Request):
        """``(response_or_None, submission)`` with the legacy 404 semantics."""
        project = self.get_project()
        if project is None:
            return Response(
                {"error": "Submission not found"}, status=status.HTTP_404_NOT_FOUND
            ), None
        submission = self.get_submission(project)
        if submission is None:
            return Response(
                {"error": "Submission not found"}, status=status.HTTP_404_NOT_FOUND
            ), None
        return None, submission

    def get(self, request: Request, project_id: str, submission_id: str) -> Response:
        error, submission = self._lookup(request)
        if error is not None:
            return error
        try:
            return Response(services.submission_detail(submission))
        except Exception as exc:  # noqa: BLE001
            logger.exception("Error retrieving submission %s", submission_id)
            return Response(
                {"error": f"Failed to retrieve submission: {exc}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    def put(self, request: Request, project_id: str, submission_id: str) -> Response:
        project = self.get_project()
        submission = self.get_submission(project) if project else None
        if submission is None:
            return Response({"error": "Submission not found"}, status=status.HTTP_404_NOT_FOUND)

        data = _json_body(request)
        submission_name = data.get("submission_name")
        if not submission_name:
            return Response(
                {"error": "submission_name is required"}, status=status.HTTP_400_BAD_REQUEST
            )

        try:
            submission.submission_name = submission_name
            submission.save(update_fields=["submission_name", "updated_at"])
            return Response(
                {
                    "message": "Submission updated successfully",
                    "submission": SubmissionSerializer(submission).data,
                }
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("Error updating submission %s", submission_id)
            return Response(
                {"error": f"Database error: {exc}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    def delete(self, request: Request, project_id: str, submission_id: str) -> Response:
        project = self.get_project()
        submission = self.get_submission(project) if project else None
        if submission is None:
            return Response({"error": "Submission not found"}, status=status.HTTP_404_NOT_FOUND)
        if not services.can_manage_submission(submission, request.user):
            return Response({"error": "Submission not found"}, status=status.HTTP_404_NOT_FOUND)

        try:
            project_id, name = submission.project_id, submission.submission_name
            services.purge_submission(submission)
            log_event(
                ActivityType.SUBMISSION_DELETED,
                project_id,
                {"submission_id": submission_id, "submission_name": name},
                user=request.user,
            )
            return Response({"message": f"Submission {submission_id} deleted successfully"})
        except Exception as exc:  # noqa: BLE001
            logger.exception("Error deleting submission %s", submission_id)
            return Response(
                {"error": f"Failed to delete submission: {exc}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


# ---------------------------------------------------------------------------
# /projects/<project_id>/submissions/<submission_id>/...
# ---------------------------------------------------------------------------
class ProjectSubmissionIsolateListView(ProjectScopedView):
    """``GET /projects/<project_id>/submissions/<submission_id>/isolates``."""

    agari_permission = "view_project_submissions"

    def get(self, request: Request, project_id: str, submission_id: str) -> Response:
        project = self.get_project()
        submission = self.get_submission(project) if project else None
        if submission is None:
            return Response({"error": "Submission not found"}, status=status.HTTP_404_NOT_FOUND)

        try:
            isolates = services.visible_isolates(submission, request.user).order_by("-created_at")
            return Response(
                {
                    "submission_id": str(submission.pk),
                    "isolates": IsolateSerializer(isolates, many=True).data,
                    "total": isolates.count(),
                }
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("Error listing isolates of submission %s", submission_id)
            return Response(
                {"error": f"Failed to list isolates: {exc}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


class ProjectSubmissionIsolateDetailView(ProjectScopedView):
    """``GET /projects/<project_id>/submissions/<submission_id>/isolates/<isolate_id>``.

    Returns the bare isolate object, not a wrapper.
    """

    agari_permission = "view_project_submissions"

    def get(
        self, request: Request, project_id: str, submission_id: str, isolate_id: str
    ) -> Response:
        project = self.get_project()
        submission = self.get_submission(project) if project else None
        if submission is None:
            return Response({"error": "Submission not found"}, status=status.HTTP_404_NOT_FOUND)

        try:
            isolate = (
                services.visible_isolates(submission, request.user).filter(pk=isolate_id).first()
            )
            if isolate is None:
                return Response({"error": "Isolate not found"}, status=status.HTTP_404_NOT_FOUND)
            return Response(IsolateSerializer(isolate).data)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Error retrieving isolate %s", isolate_id)
            return Response(
                {"error": f"Failed to retrieve isolate: {exc}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


class ProjectSubmissionUploadView(ProjectScopedView):
    """``POST /projects/<project_id>/submissions/<submission_id>/upload2``."""

    agari_permission = "upload_submission"
    parser_classes = (MultiPartParser, FormParser, JSONParser)

    def post(self, request: Request, project_id: str, submission_id: str) -> Response:
        project = self.get_project()
        submission = self.get_submission(project) if project else None
        if submission is None:
            return Response({"error": "Submission not found"}, status=status.HTTP_404_NOT_FOUND)
        if submission.status not in services.UPLOADABLE_STATUSES:
            return Response(
                {"error": f"Cannot upload files to submission in status: {submission.status}."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        upload = request.FILES.get("file")
        if upload is None:
            return Response({"error": "No file provided"}, status=status.HTTP_400_BAD_REQUEST)
        filename = str(upload.name or "")
        if not filename:
            return Response({"error": "Invalid file"}, status=status.HTTP_400_BAD_REQUEST)

        lowered = filename.lower()
        if lowered.endswith((".tsv", ".txt")):
            file_type = FileType.TSV
        elif lowered.endswith((".fasta", ".fa", ".fas")):
            file_type = FileType.FASTA
        else:
            return Response(
                {"error": "File must be TSV or FASTA format"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            record, created = services.store_upload(
                submission, filename=filename, file_type=file_type, uploaded_file=upload
            )
        except ObjectStorageError as exc:
            logger.exception("Failed to store uploaded file %s", filename)
            # The legacy message named MinIO; the store is now pluggable, so the
            # wording is neutral. Status code and shape are unchanged.
            return Response(
                {"error": f"Upload failed: {exc}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("Error uploading file %s to submission %s", filename, submission_id)
            return Response(
                {"error": f"Upload failed: {exc}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        if not created:
            return Response(
                {
                    "message": "File with same name and content already exists. Skipping upload.",
                    "submission_id": str(submission.pk),
                    "file": SubmissionFileSerializer(record).data,
                }
            )

        log_event(
            ActivityType.FILE_UPLOADED,
            project.pk,
            {
                # The legacy payload wrapped the id in a set literal, which the
                # encoder turned into a one-element list; it is a plain string now.
                "submission_id": str(submission.pk),
                "files": SubmissionFileSerializer(record).data,
            },
            user=request.user,
        )
        return Response(
            {
                "message": "File uploaded successfully",
                "submission_id": str(record.submission_id),
                "file": SubmissionFileSerializer(record).data,
            },
            status=status.HTTP_201_CREATED,
        )


class ProjectSubmissionFileView(ProjectScopedView):
    """``DELETE /projects/<project_id>/submissions/<submission_id>/files2/<file_id>``."""

    agari_permission = "upload_submission"

    def delete(
        self, request: Request, project_id: str, submission_id: str, file_id: str
    ) -> Response:
        project = self.get_project()
        submission = self.get_submission(project) if project else None
        if submission is None:
            return Response({"error": "Submission not found"}, status=status.HTTP_404_NOT_FOUND)
        if submission.status not in services.UPLOADABLE_STATUSES:
            return Response(
                {"error": f"Cannot delete files from submission in status: {submission.status}."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        record = None
        try:
            record = SubmissionFile.objects.filter(pk=file_id, submission_id=submission.pk).first()
        except Exception:  # noqa: BLE001 - a malformed id is simply "not found"
            record = None
        if record is None:
            return Response({"error": "File not found"}, status=status.HTTP_404_NOT_FOUND)

        references = 0
        if record.object_id:
            references = Isolate.objects.filter(object_id=record.object_id).count()
        if references:
            return Response(
                {
                    "error": f"Cannot delete {record.filename}: {references} isolates "
                    "reference this object"
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            services.delete_file(record)
            return Response({"message": "File deleted successfully", "file_id": str(file_id)})
        except ObjectStorageError as exc:
            logger.exception("Failed to delete object for file %s", file_id)
            return Response(
                {"error": f"Object storage deletion failed: {exc}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("Error deleting file %s", file_id)
            return Response(
                {"error": f"Deletion failed: {exc}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


class ProjectSubmissionOverwriteView(ProjectScopedView):
    """``POST /projects/<project_id>/submissions/<submission_id>/overwrite``.

    Log-only in the legacy app: the client re-uploads afterwards. Kept as it was
    so the activity trail still shows an overwrite.
    """

    agari_permission = "upload_submission"

    def post(self, request: Request, project_id: str, submission_id: str) -> Response:
        project = self.get_project()
        submission = self.get_submission(project) if project else None
        if submission is None:
            return Response({"error": "Submission not found"}, status=status.HTTP_404_NOT_FOUND)

        log_event(
            ActivityType.PROJECT_OVERWRITE,
            project.pk,
            {"submission_id": str(submission.pk)},
            user=request.user,
        )
        return Response({"message": "Project overwrite successful"})


class ProjectSubmissionValidateView(ProjectScopedView):
    """``GET``/``POST`` on ``/projects/<project_id>/submissions/<id>/validate2``."""

    agari_permissions = {"GET": "upload_submission", "POST": "upload_submission"}

    def get(self, request: Request, project_id: str, submission_id: str) -> Response:
        project = self.get_project()
        submission = self.get_submission(project) if project else None
        if submission is None:
            return Response({"error": "Submission not found"}, status=status.HTTP_404_NOT_FOUND)

        try:
            isolates = list(Isolate.objects.filter(submission_id=submission.pk))
            validation_errors: list[Any] = []
            sequence_errors: list[Any] = []
            for isolate in isolates:
                if isolate.error:
                    validation_errors.append(_as_json(isolate.error))
                if isolate.seq_error:
                    sequence_errors.append(_as_json(isolate.seq_error))

            validated = sum(1 for isolate in isolates if isolate.status == IsolateStatus.VALIDATED)
            return Response(
                {
                    "submission_id": str(submission.pk),
                    "submission_name": submission.submission_name,
                    "project_id": str(submission.project_id),
                    "project_name": submission.project.name,
                    "visibility": submission.project.privacy,
                    "status": submission.status,
                    "total_isolates": len(isolates),
                    "validated": validated,
                    "schema_errors_count": len(validation_errors),
                    "sequence_errors_count": len(sequence_errors),
                    "validation_errors": validation_errors,
                    "sequence_errors": sequence_errors,
                    "error_count": len(validation_errors) + len(sequence_errors),
                }
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("Error retrieving validation status of %s", submission_id)
            return Response(
                {"error": f"Failed to retrieve validation status: {exc}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    def post(self, request: Request, project_id: str, submission_id: str) -> Response:
        project = self.get_project()
        submission = self.get_submission(project) if project else None
        if submission is None:
            return Response({"error": "Submission not found"}, status=status.HTTP_404_NOT_FOUND)

        body = _json_body(request)
        split_on_fasta_headers = body.get("split_on_fasta_headers", True)

        # Claim the submission: the legacy UPDATE had `AND status != 'validating'`,
        # so a second concurrent request gets a 409 rather than a duplicate run.
        claimed = (
            Submission.objects.filter(pk=submission.pk)
            .exclude(status="validating")
            .update(status="validating")
        )
        submission.refresh_from_db(fields=["status"])
        if not claimed:
            return Response(
                {"error": "Validation already in progress for this submission"},
                status=status.HTTP_409_CONFLICT,
            )

        def fail(message: str, code: int = status.HTTP_400_BAD_REQUEST):
            Submission.objects.filter(pk=submission.pk).update(status="error")
            return Response(message, status=code)

        try:
            tsv_files = list(
                SubmissionFile.objects.filter(submission_id=submission.pk, file_type=FileType.TSV)
            )
            fasta_files = list(
                SubmissionFile.objects.filter(
                    submission_id=submission.pk, file_type=FileType.FASTA, is_split=False
                )
            )

            if len(tsv_files) != 1:
                return fail(
                    {
                        "status": "error",
                        "validation_errors": [
                            f"Exactly 1 TSV file required, found {len(tsv_files)}"
                        ],
                    }
                )
            if settings.REQUIRE_FASTA_FILE and len(fasta_files) < 1:
                return fail(
                    {
                        "status": "error",
                        "validation_errors": [
                            f"At least 1 FASTA file required, found {len(fasta_files)}"
                        ],
                    }
                )

            tsv_file = tsv_files[0]
            if not tsv_file.object_id:
                return fail(
                    {
                        "status": "error",
                        "validation_errors": [f"TSV file {tsv_file.filename} has no object"],
                    }
                )

            try:
                content = s3.get_object_bytes(tsv_file.object_id).decode("utf-8")
            except (ObjectStorageError, UnicodeDecodeError) as exc:
                return fail(
                    {"error": f"Validation failed: {exc}"}, status.HTTP_500_INTERNAL_SERVER_ERROR
                )

            try:
                rows = services.parse_tsv(submission, content)
            except TsvParseError as exc:
                return fail(
                    {"error": f"Validation failed: {exc}"}, status.HTTP_500_INTERNAL_SERVER_ERROR
                )

            payload = services.replace_isolates(
                submission,
                rows=rows,
                split_on_fasta_headers=bool(split_on_fasta_headers),
                schema=schema_for_project(project),
            )
            return Response(payload)
        except Exception as exc:  # noqa: BLE001 - legacy resets to `error` and reports 500
            logger.exception("Error validating submission %s", submission_id)
            with transaction.atomic():
                Submission.objects.filter(pk=submission.pk).update(status="error")
            return Response(
                {"error": f"Validation failed: {exc}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


class ProjectSubmissionPublishView(ProjectScopedView):
    """``POST /projects/<project_id>/submissions/<submission_id>/publish2``."""

    agari_permission = "publish_submission"

    def post(self, request: Request, project_id: str, submission_id: str) -> Response:
        project = self.get_project()
        submission = self.get_submission(project) if project else None
        if submission is None:
            return Response({"error": "Submission not found"}, status=status.HTTP_404_NOT_FOUND)

        ready, total = services.publish_readiness(submission)
        if ready != total or total == 0:
            return Response(
                {
                    "error": f"Cannot publish: {ready} of {total} isolates are ready. "
                    "All isolates must be validated with no errors to publish."
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        published = services.publish_isolates(submission, request.user)
        return Response({"message": f"Submission published successfully with {published} isolates"})


class ProjectSubmissionUnpublishView(ProjectScopedView):
    """``POST /projects/<project_id>/submissions/<submission_id>/unpublish2``."""

    agari_permission = "publish_submission"

    def post(self, request: Request, project_id: str, submission_id: str) -> Response:
        project = self.get_project()
        submission = self.get_submission(project) if project else None
        if submission is None:
            return Response({"error": "Submission not found"}, status=status.HTTP_404_NOT_FOUND)
        if not services.can_manage_submission(submission, request.user):
            # Same no-leak 404 as DELETE: a contributor must not learn that a
            # colleague's submission exists.
            return Response({"error": "Submission not found"}, status=status.HTTP_404_NOT_FOUND)

        reverted = services.unpublish_isolates(submission, request.user)
        return Response(
            {
                "message": f"Submission unpublished successfully. {reverted} isolates "
                "reverted to validated status"
            }
        )


# ---------------------------------------------------------------------------
# /download/...
# ---------------------------------------------------------------------------
class DownloadIsolatesView(AgariPermissionMixin, APIView):
    """``POST /download/isolates`` — TSV of the selected published isolates."""

    authentication_required = True

    def post(self, request: Request) -> Response:
        data = _json_body(request)
        isolate_ids = data.get("isolates") or []
        if not isolate_ids:
            return Response(
                {"error": "isolates list is required"}, status=status.HTTP_400_BAD_REQUEST
            )

        try:
            isolates = list(
                Isolate.objects.filter(
                    pk__in=isolate_ids,
                    status=IsolateStatus.PUBLISHED,
                    object_id__isnull=False,
                    isolate_data__isnull=False,
                )
                .filter(
                    # Sequence files and row-level metadata: public projects,
                    # or projects the caller belongs to. Isolates outside that
                    # set are treated as if they did not exist.
                    Q(submission__project__privacy=Privacy.PUBLIC)
                    | Q(submission__project_id__in=accessible_project_ids(request.user))
                )
                .select_related("submission__project__pathogen__schema")
                .order_by("tsv_row")
            )
            if not isolates:
                return Response(
                    {"error": "No valid isolates found"}, status=status.HTTP_404_NOT_FOUND
                )

            tsv_data = _build_tsv(
                [isolate.isolate_data or {} for isolate in isolates],
                columns=_schema_columns(isolate.submission.project for isolate in isolates),
            )

            download_links = []
            for isolate in isolates:
                download_links.append(
                    {
                        "isolate_id": isolate.isolate_id,
                        "project_id": str(isolate.submission.project_id),
                        "project_name": isolate.submission.project.name,
                        "download_url": s3.presigned_get_url(object_key(isolate.object_id))
                        if isolate.object_id
                        else None,
                    }
                )

            log_event(
                ActivityType.DATA_DOWNLOAD,
                isolates[0].submission.project_id,
                {"sample_count": len(isolates)},
                user=request.user,
            )
            return Response({"tsv_data": tsv_data, "download_links": download_links})
        except Exception as exc:  # noqa: BLE001
            logger.exception("Error downloading isolates")
            return Response(
                {"error": f"Download error: {exc}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


class DownloadQueryView(AgariPermissionMixin, APIView):
    """``POST /download/query`` — TSV of whatever the search query returns."""

    authentication_required = True

    def post(self, request: Request) -> Response:
        body = _json_body(request)
        if not body:
            return Response({"error": "No JSON data provided"}, status=status.HTTP_400_BAD_REQUEST)

        try:
            from apps.search.views import (
                QueryNotAllowed,
                apply_access_filter,
                normalize_client_query,
                validate_client_query,
            )

            try:
                query = normalize_client_query(body)
                if not isinstance(query, dict):
                    raise QueryNotAllowed("Invalid query body")
                validate_client_query(query)
            except (QueryNotAllowed, TypeError, ValueError) as exc:
                return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

            try:
                results = get_backend().search(apply_access_filter(query, request.user, rows=True))
            except SearchUnavailable as exc:
                return Response(
                    {"error": f"Download error: {exc}"},
                    status=status.HTTP_503_SERVICE_UNAVAILABLE,
                )

            hits = results.get("hits", {}).get("hits", [])
            if not hits:
                return Response(
                    {"error": "No matching isolates found"}, status=status.HTTP_404_NOT_FOUND
                )

            rows = [
                {
                    key: value
                    for key, value in (hit.get("_source") or {}).items()
                    if key not in _DOCUMENT_METADATA
                }
                for hit in hits
            ]
            projects = Project.objects.filter(
                pk__in=_valid_uuids((hit.get("_source") or {}).get("project_id") for hit in hits)
            ).select_related("pathogen__schema")
            return Response({"tsv_data": _build_tsv(rows, columns=_schema_columns(projects))})
        except Exception as exc:  # noqa: BLE001
            logger.exception("Error downloading isolates by query")
            return Response(
                {"error": f"Download error: {exc}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _as_json(value: Any) -> Any:
    """Decode a JSON string that was stored as text (legacy rows did this)."""
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _valid_uuids(values) -> list[uuid.UUID]:
    """The values that parse as UUIDs; search documents are not trusted to."""
    parsed = []
    for value in values:
        try:
            parsed.append(uuid.UUID(str(value)))
        except (TypeError, ValueError):
            continue
    return parsed


def _schema_columns(projects) -> list[str]:
    """The template column order of the projects' schemas, merged in order."""
    columns: dict[str, None] = {}
    seen: set = set()
    for project in projects:
        pathogen = getattr(project, "pathogen", None)
        schema = getattr(pathogen, "schema", None) if pathogen is not None else None
        if schema is None or schema.pk in seen:
            continue
        seen.add(schema.pk)
        columns.update(dict.fromkeys(column_order(schema.schema)))
    return list(columns)


def _build_tsv(rows: list[dict[str, Any]], columns: list[str] | None = None) -> str:
    """TSV text: the schema's columns first, in template order, then any other
    field in the order rows first show it.

    Row dicts cannot supply the order: they come out of Postgres ``jsonb``,
    which does not keep key order.
    """
    if not rows:
        return ""
    present: dict[str, None] = {}
    for row in rows:
        present.update(dict.fromkeys(row))
    headers = [column for column in columns or [] if column in present]
    headers += [key for key in present if key not in headers]
    lines = ["\t".join(headers)]
    for row in rows:
        lines.append("\t".join(_cell(row.get(header, "")) for header in headers))
    return "\n".join(lines)


def _cell(value: Any) -> str:
    """Render one value for a downloaded TSV cell."""
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return ", ".join(str(item) for item in value)
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)
