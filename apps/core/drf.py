"""DRF permission classes and view mixins wired to the AGARI permission engine.

Every API view must state how it is guarded. There are exactly three
declarations, and the mixin installs :class:`AgariPermission` as the view's
permission class so the declaration is always enforced::

    class ProjectDetailView(AgariPermissionMixin, APIView):
        # 1. A registry permission, optionally per HTTP method.
        agari_permissions = {"PUT": "edit_projects", "DELETE": "delete_projects"}

    class OrganisationListView(AgariPermissionMixin, APIView):
        # 2. A valid token is required, but no specific permission.
        authentication_required = True

    class PathogenListView(AgariPermissionMixin, APIView):
        # 3. Deliberately public, as the legacy Flask route was.
        public = True

A view that declares none of the three raises :class:`MisconfiguredEndpoint`
(HTTP 500) at request time and fails ``manage.py check`` (``core.E004``) before
deployment. That fail-closed default is intentional: the Flask app's
"no decorator means public" convention is exactly the kind of thing that lets a
new endpoint ship unprotected.
"""

from __future__ import annotations

from typing import Any

from rest_framework import status
from rest_framework.exceptions import APIException
from rest_framework.permissions import BasePermission

from .exceptions import NoAuthorizationHeader, PayloadPermissionDenied
from .permissions import PERMISSIONS
from .rbac import PermissionDecision, PermissionEngine

__all__ = [
    "AgariPermission",
    "AgariPermissionMixin",
    "MisconfiguredEndpoint",
    "permission_for_request",
]


class MisconfiguredEndpoint(APIException):
    """Raised when a view has no access declaration at all."""

    status_code = status.HTTP_500_INTERNAL_SERVER_ERROR
    default_detail = "This endpoint is missing an access declaration"
    default_code = "misconfigured_endpoint"


def permission_for_request(view: Any, request: Any) -> str | None:
    """Resolve the required permission for this request, if any."""
    per_method = getattr(view, "agari_permissions", None)
    if isinstance(per_method, dict):
        return per_method.get(request.method)
    return getattr(view, "agari_permission", None)


def _denied(decision: PermissionDecision) -> PayloadPermissionDenied:
    return PayloadPermissionDenied({"error": "Permission denied", "details": decision.as_details()})


class AgariPermission(BasePermission):
    """Enforces the view's declared AGARI permission or access level."""

    def has_permission(self, request, view) -> bool:  # type: ignore[override]
        self.decision: PermissionDecision | None = None
        self.permission: str | None = None

        if getattr(view, "permission_classes_override", None):
            return True

        authenticated = bool(request.user and request.user.is_authenticated)
        permission = permission_for_request(view, request)

        if permission is None:
            if getattr(view, "public", False):
                return True
            if getattr(view, "authentication_required", False):
                if not authenticated:
                    raise NoAuthorizationHeader()
                return True
            raise MisconfiguredEndpoint(
                f"{view.__class__.__name__} declares no agari_permission, "
                "authentication_required or public attribute"
            )

        if permission not in PERMISSIONS:
            # Unknown permission names fail closed; `manage.py check` catches them first.
            raise PayloadPermissionDenied(
                {
                    "error": "Permission denied",
                    "details": {"permission_checked": permission, "reason": "Unknown permission"},
                }
            )
        self.permission = permission

        resolver = getattr(view, "get_permission_object", None)
        obj = resolver() if callable(resolver) else None
        engine = PermissionEngine(request.user)
        decision = engine.check(
            permission,
            obj,
            organisation=getattr(view, "get_permission_organisation", lambda: None)(),
            project=getattr(view, "get_permission_project", lambda: None)(),
        )
        self.decision = decision
        if decision.granted:
            return True

        if not authenticated:
            # Legacy `require_auth` answered 401 {"error": "No authorization header"}.
            raise NoAuthorizationHeader()
        raise _denied(decision)

    def has_object_permission(self, request, view, obj) -> bool:  # type: ignore[override]
        permission = permission_for_request(view, request)
        if permission is None:
            return True
        decision = PermissionEngine(request.user).check(permission, obj)
        if not decision.granted:
            raise _denied(decision)
        return True


class AgariPermissionMixin:
    """Installs :class:`AgariPermission` and adds :meth:`enforce_permission`."""

    permission_classes = (AgariPermission,)

    #: Set by concrete views; documents which resource the permission is scoped to.
    agari_resource: str | None = None

    def enforce_permission(self, request, obj: Any = None, permission: str | None = None):
        """Check ``permission`` (default: the view's) against ``obj`` or raise 403."""
        required = permission or permission_for_request(self, request)
        if required is None:
            return None
        decision = PermissionEngine(request.user).check(required, obj)
        if not decision.granted:
            raise _denied(decision)
        return decision

    def check_agari_permission(
        self, request, obj: Any = None, permission: str | None = None
    ) -> bool:
        required = permission or permission_for_request(self, request)
        if required is None:
            return True
        return PermissionEngine(request.user).check(required, obj).granted
