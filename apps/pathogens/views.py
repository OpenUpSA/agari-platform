"""Pathogen and schema endpoints.

Public read access, ``create_pathogen`` for writes — identical to the legacy
``pathogen_ns`` / ``schema_ns`` blueprints.
"""

from __future__ import annotations

from typing import Any

from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.drf import AgariPermissionMixin
from apps.core.utils import first_error_message

from .models import Pathogen, Schema
from .serializers import (
    PathogenSerializer,
    PathogenWriteSerializer,
    SchemaListItemSerializer,
    SchemaSerializer,
    SchemaUploadSerializer,
)


def _project_count_annotation():
    return Count("projects", filter=Q(projects__deleted_at__isnull=True), distinct=True)


class PathogenListCreateView(AgariPermissionMixin, APIView):
    """``GET``/``POST /pathogens/``."""

    #: ``GET`` is public (the legacy route had no decorator at all).
    agari_permissions = {"POST": "create_pathogen"}
    public = True

    def _authenticated_for_write(self, request: Request) -> bool:
        return request.method != "POST"

    def get(self, request: Request) -> Response:
        include_deleted = request.GET.get("deleted", "false").lower() == "true"
        queryset = Pathogen.all_objects if include_deleted else Pathogen.objects
        queryset = (
            queryset.select_related("schema")
            .annotate(_project_count=_project_count_annotation())
            .order_by("deleted_at", "name")
        )
        serializer = PathogenSerializer(queryset, many=True)
        return Response(serializer.data)

    def post(self, request: Request) -> Response:
        if not request.data:
            return Response({"error": "No JSON data provided"}, status=status.HTTP_400_BAD_REQUEST)

        serializer = PathogenWriteSerializer(data=request.data)
        if not serializer.is_valid():
            error = serializer.errors
            if "name" in error and "already exists" in str(error["name"][0]):
                return Response({"error": str(error["name"][0])}, status=status.HTTP_409_CONFLICT)
            return Response(
                {"error": first_error_message(error)}, status=status.HTTP_400_BAD_REQUEST
            )

        with transaction.atomic():
            pathogen = serializer.save()

        return Response(
            {
                "message": "Pathogen created successfully",
                "pathogen": PathogenSerializer(pathogen).data,
            },
            status=status.HTTP_201_CREATED,
        )


class PathogenDetailView(AgariPermissionMixin, APIView):
    """``GET``/``PUT``/``DELETE /pathogens/<pathogen_id>``."""

    #: ``GET`` is public (the legacy route had no decorator at all).
    agari_permissions = {
        "PUT": "create_pathogen",
        "DELETE": "create_pathogen",
    }
    public = True

    def get(self, request: Request, pathogen_id: str) -> Response:
        pathogen = Pathogen.objects.select_related("schema").filter(pk=pathogen_id).first()
        if pathogen is None:
            return Response({"error": "Pathogen not found"}, status=status.HTTP_404_NOT_FOUND)
        return Response(PathogenSerializer(pathogen).data)

    def put(self, request: Request, pathogen_id: str) -> Response:
        if not request.data:
            return Response({"error": "No JSON data provided"}, status=status.HTTP_400_BAD_REQUEST)

        pathogen = Pathogen.objects.filter(pk=pathogen_id).first()
        if pathogen is None:
            return Response(
                {"error": "Pathogen not found or already deleted"}, status=status.HTTP_404_NOT_FOUND
            )

        serializer = PathogenWriteSerializer(pathogen, data=request.data, partial=True)
        if not serializer.is_valid():
            error = serializer.errors
            if "name" in error and "already exists" in str(error["name"][0]):
                return Response({"error": str(error["name"][0])}, status=status.HTTP_409_CONFLICT)
            return Response(
                {"error": first_error_message(error)}, status=status.HTTP_400_BAD_REQUEST
            )

        pathogen = serializer.save()
        return Response(
            {
                "message": "Pathogen updated successfully",
                "pathogen": PathogenSerializer(pathogen).data,
            }
        )

    def delete(self, request: Request, pathogen_id: str) -> Response:
        hard = request.GET.get("hard", "false").lower() == "true"

        if hard:
            pathogen = Pathogen.all_objects.filter(pk=pathogen_id).first()
            if pathogen is None:
                return Response({"error": "Pathogen not found"}, status=status.HTTP_404_NOT_FOUND)
            schema_count = Schema.all_objects.filter(pathogen_id=pathogen.pk).count()
            if schema_count:
                return Response(
                    {
                        "error": (
                            f"Cannot delete pathogen: {schema_count} schema(s) are still "
                            "associated with it. Delete schemas first or use soft delete."
                        )
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )
            name = pathogen.name
            with transaction.atomic():
                Pathogen.all_objects.filter(pk=pathogen.pk).delete()
            return Response(
                {"message": f'Pathogen "{name}" permanently deleted', "delete_type": "hard"}
            )

        name = Pathogen.objects.filter(pk=pathogen_id).values_list("name", flat=True).first()
        if name is None:
            return Response(
                {"error": "Pathogen not found or already deleted"}, status=status.HTTP_404_NOT_FOUND
            )
        Pathogen.objects.filter(pk=pathogen_id).update(deleted_at=timezone.now())
        return Response(
            {"message": f'Pathogen "{name}" deleted (can be restored)', "delete_type": "soft"}
        )


class PathogenRestoreView(AgariPermissionMixin, APIView):
    """``POST /pathogens/<pathogen_id>/restore``."""

    agari_permission = "create_pathogen"

    def post(self, request: Request, pathogen_id: str) -> Response:
        pathogen = Pathogen.all_objects.filter(pk=pathogen_id, deleted_at__isnull=False).first()
        if pathogen is None:
            return Response(
                {"error": "Pathogen not found or not deleted"}, status=status.HTTP_404_NOT_FOUND
            )
        if Pathogen.objects.filter(name=pathogen.name).exclude(pk=pathogen.pk).exists():
            return Response(
                {"error": "Cannot restore: A pathogen with this name already exists"},
                status=status.HTTP_409_CONFLICT,
            )
        pathogen.restore()
        return Response(
            {
                "message": f'Pathogen "{pathogen.name}" restored successfully',
                "pathogen": PathogenSerializer(pathogen).data,
            }
        )


class SchemaListCreateView(AgariPermissionMixin, APIView):
    """``GET``/``POST /schemas/``."""

    #: ``GET`` is public (the legacy route had no decorator at all).
    agari_permissions = {"POST": "create_pathogen"}
    public = True

    def get(self, request: Request) -> Response:
        queryset = Schema.objects.select_related("pathogen").order_by("pathogen__name", "-version")
        pathogen_id = request.GET.get("pathogen_id")
        if pathogen_id:
            queryset = queryset.filter(pathogen_id=pathogen_id)
        return Response(SchemaListItemSerializer(queryset, many=True).data)

    def post(self, request: Request) -> Response:
        if "metadata" not in request.data or "file" not in request.data:
            return Response(
                {"error": "Missing metadata or file in multipart form data"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = SchemaUploadSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                {"error": first_error_message(serializer.errors)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        metadata = serializer.validated_data["metadata"]
        pathogen = Pathogen.objects.filter(pk=metadata["pathogen_id"]).first()
        if pathogen is None:
            return Response({"error": "Pathogen not found"}, status=status.HTTP_404_NOT_FOUND)

        try:
            with transaction.atomic():
                schema = Schema.objects.create(
                    pathogen=pathogen,
                    name=metadata["name"],
                    description=metadata.get("description") or "",
                    schema=serializer.schema_payload,
                )
        except IntegrityError as exc:  # pragma: no cover - defensive
            return Response({"error": str(exc)}, status=status.HTTP_409_CONFLICT)

        return Response(
            {"message": "Schema created successfully", "schema": SchemaSerializer(schema).data},
            status=status.HTTP_201_CREATED,
        )


class SchemaDetailView(AgariPermissionMixin, APIView):
    """``GET /schemas/<schema_id>`` — public."""

    public = True
    authentication_classes: list[Any] = []
    permission_classes = [AllowAny]

    def get(self, request: Request, schema_id: str) -> Response:
        schema = Schema.objects.select_related("pathogen").filter(pk=schema_id).first()
        if schema is None:
            return Response({"error": "Schema not found"}, status=status.HTTP_404_NOT_FOUND)
        return Response(SchemaSerializer(schema).data)
