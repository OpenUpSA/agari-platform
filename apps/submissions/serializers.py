"""Serializers for submissions, isolates and uploaded files.

The legacy endpoints returned raw ``SELECT *`` rows, so the field lists below are
the column names the React client already reads. Extra fields are additive.
"""

from __future__ import annotations

from rest_framework import serializers

from .models import Isolate, Submission, SubmissionFile


class SubmissionSerializer(serializers.ModelSerializer):
    """A submission row, with the ``file_count``/``filenames`` aggregates."""

    file_count = serializers.SerializerMethodField()
    filenames = serializers.SerializerMethodField()
    isolate_count = serializers.SerializerMethodField()

    class Meta:
        model = Submission
        fields = (
            "id",
            "project_id",
            "submission_name",
            "status",
            "error",
            "user_id",
            "created_at",
            "updated_at",
            "file_count",
            "filenames",
            "isolate_count",
        )
        read_only_fields = fields

    def get_file_count(self, obj: Submission) -> int:
        annotated = getattr(obj, "file_count", None)
        if annotated is not None:
            return annotated
        return obj.files.count()

    def get_filenames(self, obj: Submission) -> list[str]:
        return list(obj.files.order_by("filename").values_list("filename", flat=True))

    def get_isolate_count(self, obj: Submission) -> int:
        annotated = getattr(obj, "isolate_count", None)
        if annotated is not None:
            return annotated
        return obj.isolates.filter(deleted_at__isnull=True).count()


class IsolateSerializer(serializers.ModelSerializer):
    """An isolate row. ``error``/``seq_error`` are passed through as stored."""

    class Meta:
        model = Isolate
        fields = (
            "id",
            "submission_id",
            "object_id",
            "isolate_data",
            "tsv_row",
            "error",
            "status",
            "seq_error",
            "isolate_id",
            "created_at",
            "updated_at",
            "deleted_at",
        )
        read_only_fields = fields


class SubmissionFileSerializer(serializers.ModelSerializer):
    """An uploaded object. ``object_id`` is the bucket key."""

    class Meta:
        model = SubmissionFile
        fields = (
            "id",
            "submission_id",
            "isolate_id",
            "filename",
            "file_type",
            "object_id",
            "file_size",
            "md5_hash",
            "is_split",
            "parent_file_id",
            "created_at",
        )
        read_only_fields = fields
