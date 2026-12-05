"""Project endpoints.

Every route keeps the legacy path, method, status code and response body. The
visibility rules from ``app.py`` are reimplemented as queryset filters and the
authorisation checks delegate to :class:`apps.core.rbac.PermissionEngine`.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from django.db import transaction
from django.db.models import Q
from rest_framework import status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.activity.services import log_event
from apps.core.drf import AgariPermissionMixin
from apps.core.enums import ActivityType, ProjectRole
from apps.core.rbac import PermissionEngine, accessible_project_ids
from apps.core.utils import first_error_message
from apps.pathogens.models import Pathogen

from .models import Project, ProjectMembership
from .serializers import (
    ProjectMemberSerializer,
    ProjectSerializer,
    ProjectUserSerializer,
    ProjectWriteSerializer,
    role_buckets,
)

#: Query string that turns a soft delete into a permanent one (``?hard=true``).
_DEFAULT_PAGE_LIMIT = 20
_MAX_PAGE_LIMIT = 100


def _project_queryset():
    return Project.objects.select_related("pathogen", "organisation")


def visible_projects(user: Any):
    """The projects ``user`` is allowed to list and open.

    Public projects are visible to everyone. Private and semi-private projects
    are visible to their members and to people holding a full role (owner,
    admin, contributor, viewer) in their organisation — see
    ``apps.core.rbac.accessible_project_ids``. Semi-private data still reaches
    everyone as aggregates on the dashboard (UAT RBAC-05/06), but its project
    page is for members. An ``org-partial`` membership and a stale
    ``primary_organisation`` grant nothing.
    """
    queryset = _project_queryset()
    public = Q(privacy="public")
    if getattr(user, "is_authenticated", False):
        return queryset.filter(public | Q(pk__in=accessible_project_ids(user)))
    return queryset.filter(public)


class ProjectListCreateView(AgariPermissionMixin, APIView):
    """``GET`` (public) and ``POST`` on ``/projects/``."""

    #: ``GET`` is public — the legacy route had no auth decorator.
    agari_permissions = {"POST": "create_project"}
    public = True

    def get(self, request: Request) -> Response:
        try:
            page = int(request.query_params.get("page") or 1)
            limit = min(
                int(request.query_params.get("limit") or _DEFAULT_PAGE_LIMIT), _MAX_PAGE_LIMIT
            )
        except (TypeError, ValueError):
            return Response(
                {"error": "Invalid page or limit parameter"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if page < 1 or limit < 1:
            return Response(
                {"error": "Page and limit must be positive integers"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        filter_org_id = request.query_params.get("organisation_id")
        filter_pathogen_id = request.query_params.get("pathogen_id")
        search_term = request.query_params.get("search")

        queryset = visible_projects(request.user)

        if filter_org_id:
            queryset = queryset.filter(organisation_id=filter_org_id)
        if filter_pathogen_id:
            try:
                UUID(filter_pathogen_id)
            except (TypeError, ValueError):
                return Response(
                    {
                        "error": (
                            f"Invalid pathogen_id format: {filter_pathogen_id}. "
                            "Must be a valid UUID."
                        )
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )
            queryset = queryset.filter(pathogen_id=filter_pathogen_id)
        if search_term:
            queryset = queryset.filter(
                Q(name__icontains=search_term) | Q(description__icontains=search_term)
            )

        queryset = queryset.order_by("name")
        total_count = queryset.count()
        offset = (page - 1) * limit
        projects = queryset[offset : offset + limit]

        total_pages = (total_count + limit - 1) // limit
        return Response(
            {
                "projects": ProjectSerializer(projects, many=True).data,
                "pagination": {
                    "page": page,
                    "limit": limit,
                    "total_count": total_count,
                    "total_pages": total_pages,
                    "has_next": page < total_pages,
                    "has_prev": page > 1,
                },
                "filters": {
                    "organisation_id": filter_org_id,
                    "pathogen_id": filter_pathogen_id,
                    "search": search_term,
                },
            }
        )

    def post(self, request: Request) -> Response:
        if not request.data:
            return Response({"error": "No JSON data provided"}, status=status.HTTP_400_BAD_REQUEST)

        organisation = _organisation_for_new_project(request.user)
        if organisation is None:
            return Response(
                {"error": "User does not belong to any organization"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        # The role that let the request through may be held in another
        # organisation: the project must land in one where it is held.
        self.enforce_permission(request, organisation, permission="create_project")

        name = request.data.get("name")
        pathogen_id = request.data.get("pathogen_id")
        if not name:
            return Response(
                {"error": "Project name is required"}, status=status.HTTP_400_BAD_REQUEST
            )
        if not pathogen_id:
            return Response(
                {"error": "Associated pathogen_id is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        pathogen = Pathogen.all_objects.filter(pk=pathogen_id).first()
        if pathogen is None:
            return Response(
                {"error": f'Pathogen with id "{pathogen_id}" not found'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = ProjectWriteSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                {"error": first_error_message(serializer.errors)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        privacy = serializer.validated_data.get("privacy") or "public"
        with transaction.atomic():
            project = Project.objects.create(
                name=name,
                description=request.data.get("description") or "",
                pathogen=pathogen,
                user=request.user,
                organisation=organisation,
                privacy=privacy,
            )
            ProjectMembership.objects.create(
                user=request.user, project=project, role=ProjectRole.ADMIN
            )

        log_event(
            ActivityType.PROJECT_CREATED,
            organisation.pk if organisation else project.pk,
            {"project_id": project.pk, "project_name": project.name, "privacy": privacy},
            user=request.user,
        )
        return Response(
            {"message": "Project created successfully", "project": ProjectSerializer(project).data},
            status=status.HTTP_201_CREATED,
        )


class ProjectDetailView(AgariPermissionMixin, APIView):
    """``GET`` (public), ``PUT`` and ``DELETE`` on ``/projects/<project_id>``."""

    #: ``GET`` is public — the legacy route had no auth decorator.
    agari_permissions = {"PUT": "edit_projects", "DELETE": "delete_projects"}
    public = True

    def get_permission_object(self):
        return Project.all_objects.filter(pk=self.kwargs.get("project_id")).first()

    def get(self, request: Request, project_id: str) -> Response:
        project = visible_projects(request.user).filter(pk=project_id).first()
        if project is None:
            return Response(
                {"error": "Project not found or access denied"},
                status=status.HTTP_404_NOT_FOUND,
            )
        return Response(ProjectSerializer(project).data)

    def put(self, request: Request, project_id: str) -> Response:
        if not request.data:
            return Response({"error": "No JSON data provided"}, status=status.HTTP_400_BAD_REQUEST)

        project = Project.objects.filter(pk=project_id).first()
        if project is None:
            return Response(
                {"error": "Project not found or already deleted"},
                status=status.HTTP_404_NOT_FOUND,
            )

        data = request.data
        updates: dict[str, Any] = {}
        if "name" in data:
            if not data["name"]:
                return Response(
                    {"error": "Project name cannot be empty"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            updates["name"] = data["name"]
        if "description" in data:
            updates["description"] = data["description"] or ""
        if "pathogen_id" in data:
            pathogen = Pathogen.all_objects.filter(pk=data["pathogen_id"]).first()
            if pathogen is None:
                return Response(
                    {"error": f'Pathogen with id "{data["pathogen_id"]}" not found'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            updates["pathogen"] = pathogen
        if "privacy" in data:
            if data["privacy"] not in {"public", "private", "semi-private"}:
                return Response(
                    {"error": "privacy must be one of: public, private, semi-private"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            updates["privacy"] = data["privacy"]

        if not updates:
            return Response(
                {"error": "No valid fields provided for update"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        previous_privacy = project.privacy
        for field, value in updates.items():
            setattr(project, field, value)
        project.save()

        if "privacy" in updates:
            _sync_project_privacy(project)
            if updates["privacy"] != previous_privacy:
                log_event(
                    ActivityType.PROJECT_PRIVACY,
                    project.pk,
                    {
                        "project_name": project.name,
                        "previous_privacy": previous_privacy,
                        "new_privacy": project.privacy,
                    },
                    user=request.user,
                )

        return Response(
            {
                "message": "Project updated successfully",
                "project": ProjectSerializer(project).data,
            }
        )

    def delete(self, request: Request, project_id: str) -> Response:
        hard_delete = (request.query_params.get("hard") or "false").lower() == "true"

        if hard_delete:
            project = Project.all_objects.filter(pk=project_id).first()
            if project is None:
                return Response({"error": "Project not found"}, status=status.HTTP_404_NOT_FOUND)
            name = project.name
            _log_project_deleted(project, request.user, hard=True)
            project.hard_delete()
            return Response(
                {"message": f'Project "{name}" permanently deleted', "delete_type": "hard"}
            )

        project = Project.objects.filter(pk=project_id).first()
        if project is None:
            return Response(
                {"error": "Project not found or already deleted"},
                status=status.HTTP_404_NOT_FOUND,
            )
        name = project.name
        _log_project_deleted(project, request.user, hard=False)
        project.delete()
        return Response(
            {"message": f'Project "{name}" deleted (can be restored)', "delete_type": "soft"}
        )


class ProjectRestoreView(AgariPermissionMixin, APIView):
    """``POST /projects/<project_id>/restore``.

    The legacy handler was decorated with ``@require_permission('create_projects')``
    — a permission that does not exist in the registry, so the registry check
    denied every non-system-admin. ``system_admin_access`` reproduces exactly
    that effective behaviour while using a real permission name.
    """

    agari_permission = "system_admin_access"

    def post(self, request: Request, project_id: str) -> Response:
        project = Project.all_objects.filter(pk=project_id, deleted_at__isnull=False).first()
        if project is None:
            return Response(
                {"error": "Project not found or not deleted"},
                status=status.HTTP_404_NOT_FOUND,
            )
        project.deleted_at = None
        project.save(update_fields=["deleted_at", "updated_at"])
        return Response(
            {
                "message": f'Project "{project.name}" restored successfully',
                "project": ProjectSerializer(project).data,
            }
        )


class ProjectUsersView(AgariPermissionMixin, APIView):
    """``GET``/``POST`` on ``/projects/<project_id>/users``."""

    agari_permissions = {
        "GET": "view_project_users",
        "POST": "manage_project_users",
    }

    def get_permission_object(self):
        return Project.objects.filter(pk=self.kwargs.get("project_id")).first()

    def get(self, request: Request, project_id: str) -> Response:
        project = _live_project(project_id)
        if project is None:
            return Response({"error": "Project not found"}, status=status.HTTP_404_NOT_FOUND)

        buckets = role_buckets(project)
        admins = ProjectUserSerializer(buckets[ProjectRole.ADMIN], many=True).data
        contributors = ProjectUserSerializer(buckets[ProjectRole.CONTRIBUTOR], many=True).data
        viewers = ProjectUserSerializer(buckets[ProjectRole.VIEWER], many=True).data
        return Response(
            {
                "project_id": str(project.pk),
                "project_admins": admins,
                "project_contributors": contributors,
                "project_viewers": viewers,
                "total_users": len(admins) + len(contributors) + len(viewers),
            }
        )

    def post(self, request: Request, project_id: str) -> Response:
        project = _live_project(project_id)
        if project is None:
            return Response({"error": "Project not found"}, status=status.HTTP_404_NOT_FOUND)

        if not request.data:
            return Response({"error": "No JSON data provided"}, status=status.HTTP_400_BAD_REQUEST)

        data = request.data
        user_id = data.get("user_id")
        role = data.get("role")
        redirect_uri = data.get("redirect_uri")

        if not user_id or role not in {choice.value for choice in ProjectRole}:
            return Response(
                {
                    "error": (
                        "user_id and valid role (project-admin, project-contributor, "
                        "project-viewer) are required"
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not redirect_uri:
            return Response(
                {"error": "redirect_uri is required for acceptance link"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        from apps.accounts.models import User

        user = User.objects.filter(pk=user_id).first()
        if user is None:
            return Response({"error": "User not found"}, status=status.HTTP_404_NOT_FOUND)

        if data.get("force_role"):
            from .services import add_project_member

            add_project_member(project, user, role)
            log_event(
                ActivityType.USER_ADDED,
                project.pk,
                {"email": user.email, "role": role},
                user=request.user,
            )
            return Response(f"User role updated for project {project.pk}")

        from apps.invites.services import issue_project_invite

        payload, http_status = issue_project_invite(
            user=user,
            project=project,
            role=role,
            redirect_uri=redirect_uri,
            invited_by=request.user,
        )
        return Response(payload, status=http_status)


class ProjectUserDetailView(AgariPermissionMixin, APIView):
    """``DELETE /projects/<project_id>/users/<user_id>``."""

    agari_permission = "manage_project_users"

    def get_permission_object(self):
        return Project.objects.filter(pk=self.kwargs.get("project_id")).first()

    def delete(self, request: Request, project_id: str, user_id: str) -> Response:
        project = _live_project(project_id)
        if project is None:
            return Response({"error": "Project not found"}, status=status.HTTP_404_NOT_FOUND)

        memberships = list(
            ProjectMembership.objects.filter(project=project, user_id=user_id).alive()
        )
        if not memberships:
            return Response({"message": "User was not associated with the project"})

        removed_roles = [membership.role for membership in memberships]
        for membership in memberships:
            membership.soft_delete()
        removed = memberships[0].user
        log_event(
            ActivityType.PROJECT_USER_DELETED,
            project.pk,
            {"email": removed.email, "removed_roles": removed_roles},
            user=request.user,
        )

        return Response(
            {
                "message": "User removed from project successfully",
                "user_id": str(user_id),
                "project_id": str(project.pk),
                "removed_roles": removed_roles,
            }
        )


class ProjectMemberDetailView(AgariPermissionMixin, APIView):
    """``GET /projects/<project_id>/members/<user_id>`` — *additive*.

    The legacy project-user listing is grouped by role, which makes it awkward
    for a client to answer "what role does this user have here?". This endpoint
    answers that directly; it does not replace anything.
    """

    agari_permission = "view_project_users"

    def get_permission_object(self):
        return Project.objects.filter(pk=self.kwargs.get("project_id")).first()

    def get(self, request: Request, project_id: str, user_id: str) -> Response:
        project = _live_project(project_id)
        if project is None:
            return Response({"error": "Project not found"}, status=status.HTTP_404_NOT_FOUND)

        membership = ProjectMembership.objects.filter(
            project=project, user_id=user_id, deleted_at__isnull=True
        ).first()
        if membership is None:
            return Response(
                {"error": "User is not a member of this project"},
                status=status.HTTP_404_NOT_FOUND,
            )
        return Response(ProjectMemberSerializer(membership).data)


def _log_project_deleted(project: Project, user, *, hard: bool) -> None:
    """Organisation-level record of a deleted project (UAT PROJ-04/PROF-04)."""
    log_event(
        ActivityType.PROJECT_DELETED,
        project.organisation_id or project.pk,
        {
            "project_id": project.pk,
            "project_name": project.name,
            "delete_type": "hard" if hard else "soft",
        },
        user=user,
    )


def _live_project(project_id: str) -> Project | None:
    return _project_queryset().filter(pk=project_id).first()


def _organisation_for_new_project(user):
    """The primary organisation if the user may create projects there, else the
    first organisation where they may; failing both, the primary or first
    membership organisation (the caller's permission check then refuses it)."""
    engine = PermissionEngine(user)
    fallback = user.primary_organisation or _first_membership_organisation(user)
    if fallback is not None and engine.check("create_project", fallback).granted:
        return fallback
    for membership in (
        user.organisation_memberships.filter(deleted_at__isnull=True)
        .select_related("organisation")
        .order_by("created_at")
    ):
        if engine.check("create_project", membership.organisation).granted:
            return membership.organisation
    return fallback


def _first_membership_organisation(user):
    membership = (
        user.organisation_memberships.filter(deleted_at__isnull=True)
        .select_related("organisation")
        .order_by("created_at")
        .first()
    )
    return membership.organisation if membership else None


def _sync_project_privacy(project: Project) -> None:
    """Refresh the search index after a privacy change.

    The legacy handler called ``update_project_visibility_in_elastic`` inline.
    Indexing must never break the write path, so failures are logged and
    swallowed.
    """
    try:
        from apps.search.tasks import update_project_visibility_now

        update_project_visibility_now(str(project.pk), str(project.privacy))
    except Exception:  # pragma: no cover - search is best-effort
        import logging

        logging.getLogger(__name__).exception(
            "Failed to sync project %s visibility to the search index", project.pk
        )
