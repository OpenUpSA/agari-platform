"""Serializers for pathogens and submission schemas.

Field names match the legacy SQL ``SELECT`` lists exactly so the React client
needs no changes.
"""

from __future__ import annotations

from rest_framework import serializers

from .models import Pathogen, Schema


class PathogenSerializer(serializers.ModelSerializer):
    """Mirrors the legacy ``SELECT id, name, scientific_name, description, schema_id, ...``."""

    schema_id = serializers.UUIDField(read_only=True, allow_null=True)
    schema_name = serializers.CharField(source="schema.name", read_only=True, default=None)
    schema_version = serializers.IntegerField(source="schema.version", read_only=True, default=None)
    project_count = serializers.SerializerMethodField()

    class Meta:
        model = Pathogen
        fields = (
            "id",
            "name",
            "scientific_name",
            "description",
            "schema_id",
            "schema_name",
            "schema_version",
            "project_count",
            "created_at",
            "updated_at",
            "deleted_at",
        )
        read_only_fields = ("id", "created_at", "updated_at", "deleted_at")

    def get_project_count(self, obj: Pathogen) -> int | None:
        annotated = getattr(obj, "_project_count", None)
        return annotated


class PathogenWriteSerializer(serializers.ModelSerializer):
    """POST/PUT body for ``/pathogens``.

    ``name`` and ``scientific_name`` are required on create, matching the legacy
    400 responses ("Pathogen name is required" / "Scientific name is required").

    The active schema is set through ``schema_id`` — the field name the legacy
    handler read and the React client posts. Without it a pathogen can never be
    pointed at a schema, and every validation fails with "has no schema".
    """

    schema_id = serializers.PrimaryKeyRelatedField(
        source="schema",
        queryset=Schema.objects.all(),
        required=False,
        allow_null=True,
    )
    #: The model column is ``blank=True``, so DRF would let a create through
    #: without it. The legacy handler rejected that ("Scientific name is
    #: required"), so the requirement is spelled out here.
    scientific_name = serializers.CharField(required=False, allow_blank=True)

    class Meta:
        model = Pathogen
        fields = ("name", "scientific_name", "description", "schema_id")

    def validate_name(self, value: str) -> str:
        queryset = Pathogen.all_objects.exclude(pk=self.instance.pk if self.instance else None)
        if queryset.filter(name=value).exists():
            raise serializers.ValidationError(f'Pathogen with name "{value}" already exists')
        return value

    def validate(self, attrs):
        if not self.instance:
            if not attrs.get("name"):
                raise serializers.ValidationError({"name": "Pathogen name is required"})
            if not attrs.get("scientific_name"):
                raise serializers.ValidationError(
                    {"scientific_name": "Scientific name is required"}
                )
        return attrs


class SchemaSerializer(serializers.ModelSerializer):
    """Mirrors ``SELECT s.id, s.name, s.description, s.version, p.name AS pathogen_name``."""

    pathogen_name = serializers.CharField(source="pathogen.name", read_only=True, default=None)

    class Meta:
        model = Schema
        fields = (
            "id",
            "name",
            "description",
            "version",
            "pathogen_id",
            "pathogen_name",
            "schema",
            "created_at",
            "updated_at",
        )
        read_only_fields = ("id", "version", "created_at", "updated_at")


class SchemaListItemSerializer(serializers.ModelSerializer):
    """The lighter list projection used by ``GET /schemas``."""

    pathogen_name = serializers.CharField(source="pathogen.name", read_only=True, default=None)

    class Meta:
        model = Schema
        fields = ("id", "name", "description", "version", "pathogen_id", "pathogen_name")


class SchemaUploadSerializer(serializers.Serializer):
    """``POST /schemas`` multipart body: ``metadata`` (JSON string) + ``file``."""

    metadata = serializers.JSONField()
    file = serializers.FileField()

    def validate_metadata(self, value):
        if isinstance(value, str):
            import json

            try:
                value = json.loads(value)
            except json.JSONDecodeError as exc:
                raise serializers.ValidationError(f"Invalid JSON in metadata: {exc}") from exc
        if not isinstance(value, dict):
            raise serializers.ValidationError("metadata must be a JSON object")
        if not value.get("name"):
            raise serializers.ValidationError("Schema name is required")
        if not value.get("pathogen_id"):
            raise serializers.ValidationError("Pathogen ID is required")
        return value

    def validate_file(self, value):
        import json

        try:
            payload = json.loads(value.read().decode("utf-8"))
        except UnicodeDecodeError as exc:
            raise serializers.ValidationError(f"Invalid file encoding: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise serializers.ValidationError(f"Invalid JSON in uploaded file: {exc}") from exc
        finally:
            value.seek(0)
        if not isinstance(payload, dict):
            raise serializers.ValidationError("Schema file must contain a JSON object")
        self._schema_payload = payload
        return value

    @property
    def schema_payload(self) -> dict:
        return getattr(self, "_schema_payload", {})
