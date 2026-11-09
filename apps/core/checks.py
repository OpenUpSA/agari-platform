"""Django system checks that protect the API contract.

These run on ``manage.py check`` and on every ``migrate``, so an accidental edit
to the permission registry fails fast instead of silently breaking the frontend.
"""

from __future__ import annotations

from django.core.checks import Error, Warning, register

from .permissions import PERMISSIONS, Scope, scope_for

#: Frozen snapshot of the permission names the React client is known to call.
#: Adding a permission is safe; renaming or removing one is a breaking change.
CONTRACT_PERMISSION_NAMES: frozenset[str] = frozenset(
    {
        "system_admin_access",
        "create_user",
        "manage_users",
        "view_users",
        "create_org",
        "delete_org",
        "manage_org_settings",
        "add_org_members",
        "remove_org_members",
        "change_org_member_roles",
        "view_org_members",
        "change_org_owner",
        "create_pathogen",
        "edit_pathogen",
        "delete_pathogen",
        "view_pathogens",
        "create_project",
        "edit_projects",
        "delete_projects",
        "view_projects",
        "view_project_users",
        "manage_project_users",
        "view_project_submissions",
        "view_studies",
        "create_study",
        "edit_study",
        "delete_study",
        "list_study_users",
        "manage_study_users",
        "submit_to_study",
        "upload_analysis",
        "upload_submission",
        "publish_submission",
        "unpublish_submission",
        "download_isolates",
        "view_activity_log",
    }
)


@register("core")
def check_permission_registry(app_configs, **kwargs):
    """The registry must be a superset of the published API contract."""
    issues = []
    missing = CONTRACT_PERMISSION_NAMES - set(PERMISSIONS)
    if missing:
        issues.append(
            Error(
                f"Permission registry is missing contract entries: {sorted(missing)}",
                hint="Restore them in apps/core/permissions.py; the frontend depends on them.",
                id="core.E001",
            )
        )
    extra = set(PERMISSIONS) - CONTRACT_PERMISSION_NAMES
    if extra:
        issues.append(
            Warning(
                f"Permission registry has entries not in the published contract: {sorted(extra)}",
                hint="Fine if intentional — update CONTRACT_PERMISSION_NAMES and the docs.",
                id="core.W001",
            )
        )
    for name, roles in PERMISSIONS.items():
        if not name or name != name.strip() or " " in name:
            issues.append(
                Error(
                    f"Permission name {name!r} is not a valid identifier",
                    id="core.E002",
                )
            )
        if len(set(roles)) != len(roles):
            issues.append(Warning(f"Permission {name!r} lists duplicate roles", id="core.W002"))
    return issues


@register("core")
def check_scope_derivation(app_configs, **kwargs):
    """Every non-public permission must resolve to a scope the engine can enforce."""
    issues = []
    for name in PERMISSIONS:
        if scope_for(name) not in (Scope.GLOBAL, Scope.ORGANISATION, Scope.PROJECT):
            issues.append(Error(f"Permission {name!r} has no derivable scope", id="core.E003"))
    return issues


def _iter_api_views(urlpatterns, prefix=""):
    """Yield ``(route, view_class)`` for every DRF ``APIView`` in the URL conf."""
    from django.urls import URLPattern, URLResolver
    from rest_framework.views import APIView

    for pattern in urlpatterns:
        route = prefix + str(pattern.pattern)
        if isinstance(pattern, URLResolver):
            yield from _iter_api_views(pattern.url_patterns, prefix=route)
            continue
        if not isinstance(pattern, URLPattern):
            continue
        callback = pattern.callback
        view_class = getattr(callback, "view_class", None)
        if view_class is None or not issubclass(view_class, APIView):
            continue
        yield route, view_class


@register("core")
def check_view_access_declarations(app_configs, **kwargs):
    """Every API view must declare how it is guarded.

    ``AgariPermission`` fails closed at request time, but a 500 in production is
    a bad way to find out; this check turns it into a deployment-time error.
    """
    from django.urls import get_resolver

    from .permissions import PERMISSIONS

    issues = []
    seen: set[type] = set()
    try:
        patterns = get_resolver().url_patterns
    except Exception:  # pragma: no cover - URL conf not importable yet
        return issues

    for route, view_class in _iter_api_views(patterns):
        if view_class in seen:
            continue
        seen.add(view_class)

        if getattr(view_class, "public", False) or getattr(
            view_class, "authentication_required", False
        ):
            continue
        if getattr(view_class, "permission_classes_override", False):
            continue

        declared = getattr(view_class, "agari_permissions", None)
        if isinstance(declared, dict):
            unknown = {name for name in declared.values() if name not in PERMISSIONS}
            if unknown:
                issues.append(
                    Error(
                        f"{view_class.__name__} ({route}) references unknown permissions: "
                        f"{sorted(unknown)}",
                        id="core.E005",
                    )
                )
                continue
            if declared:
                continue

        single = getattr(view_class, "agari_permission", None)
        if single and single in PERMISSIONS:
            continue
        if single:
            issues.append(
                Error(
                    f"{view_class.__name__} ({route}) references unknown permission {single!r}",
                    id="core.E005",
                )
            )
            continue

        issues.append(
            Error(
                f"{view_class.__name__} ({route}) has no access declaration",
                hint=(
                    "Add agari_permission(s), authentication_required = True or "
                    "public = True, and document why."
                ),
                id="core.E004",
            )
        )
    return issues
