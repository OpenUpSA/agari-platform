# 0002 — RBAC on Django groups, membership rows and a permission registry

* Status: accepted
* Scope: `apps/core`, `apps/organisations`, `apps/projects`, `apps/accounts`

## Context

The legacy authorisation model was distributed across three places:

1. `agari-folio/permissions.py` — the source of truth. A flat map of
   `permission → required roles`, e.g.
   `"view_project_submissions": [system-admin, agari-org-owner, agari-org-admin,
   agari-org-viewer, attr-project-admin, attr-project-contributor,
   attr-project-viewer]`. The `attr-` prefix meant "project-specific", and the
   same map was re-exported to the frontend by `GET /info/permissions` so the UI
   could hide controls.
2. Keycloak — the roles themselves. A user held realm roles (`agari-org-owner`)
   plus attributes (`project-admin → [project_id]`) that stood in for project
   memberships, and org membership was the `organisation_id` claim.
3. `auth.py` — the enforcement: `require_auth` / `require_permission` decorators
   and a `check_permission()` that walked role → org → project attributes and
   returned an `access_details` dict (`permission_checked`, `checks_performed`,
   `access_granted_by`, `reason`, `required_roles`, `attribute_checks`).

The frontend depends on the exact strings in (1) and the payload shape in (3):
both are published by `/info/permissions` and `/info/permissions/check`. The
requirement was to keep them *and* to stop maintaining roles in Keycloak.

## Decision

Three layers, each doing one job:

1. **The registry stays data, in code.**
   [`apps/core/permissions.py`](../../apps/core/permissions.py) is a verbatim
   port of the legacy map (`PERMISSIONS: Mapping[str, tuple[Role, ...]]`, plus
   `ROLE_CATALOGUE` describing each role). `scope_for()` derives
   `global | organisation | project` from the role list, so scope is never a
   second hand-maintained table. `/info/permissions` serves this mapping and
   `/info/permissions/meta` the catalogue.

2. **Roles are Django `Group`s; memberships are rows.**
   `manage.py sync_roles` materialises every role as a `RoleDefinition` with a
   Django `Group`, creates one `auth.Permission` per registry entry, and wires
   `group.permissions` from the registry — `system-admin` holds every permission,
   which is what makes Django-native gating (`user.has_perm("core.delete_org")`)
   and the Unfold admin work without consulting the engine. Membership lives in
   `OrganisationMembership(organisation, user, role)` and
   `ProjectMembership(project, user, role)`, both soft-deletable, replacing the
   Keycloak attributes.

3. **One engine evaluates, one payload reports.**
   [`apps/core/rbac.py`](../../apps/core/rbac.py) runs the legacy check order —
   `system_admin_check` → `public_project_check` → `org_role_check` →
   `attribute_role_check` — and returns a `PermissionDecision` whose
   `as_details()` is byte-compatible with the legacy `access_details`. Both
   `/info/permissions/check` and the DRF permission layer
   ([`apps/core/drf.py`](../../apps/core/drf.py)) call the same engine, so the UI's
   "why was I denied?" answer can never disagree with the enforcement decision.

Views declare intent with `agari_permission` (or `agari_permissions` per HTTP
method) and `AgariPermissionMixin` resolves the object, calls the engine and
raises a 403 carrying the decision payload. `authentication_required` and
`public` are real, explicit declarations; a view that declares neither fails
`core.E004` at boot rather than defaulting to allow or deny.

## Consequences

* Adding a permission is a one-line registry change plus `sync_roles`. No Keycloak
  realm import, no drift between environments.
* The frontend keeps working unchanged, including its ability to render a denial
  reason.
* Membership is a foreign key, so organisation-scoped queries are joins rather
  than `String` comparisons against Keycloak ids (ADR 0001,
  [../deviations.md](../deviations.md) §4).
* `sync_roles` is safe to re-run — it reconciles, reports counts and makes the
  groups match the registry exactly — so it is part of deployment
  (chart `migrate` job) rather than a manual step.
* Two truths exist for "does this user have X": `user.has_perm()` (Django, used by
  the admin) and the engine (used by the API). They agree because the same
  registry feeds both, but a test that grants a permission by hand can still
  diverge from a test that grants a role — `tests/test_rbac.py` uses the engine
  path exclusively for that reason.

## Alternatives considered

* **`django-guardian`** (per-object permissions). Attractive for project-level
  roles, but it models grants, not *roles*: the legacy contract is role-shaped
  (`attr-project-admin`), exposes role names in responses, and derives
  project-specific checks from the role list. Guardian would have added a second
  authorisation system (its tables plus the registry) and a per-object row per
  grant, with no answer for the `checks_performed`/`reason` payload.
* **`rules` / `dry-rest-permissions` / plain `has_perm`.** Predicates in code
  cannot serve `/info/permissions` — the frontend needs the map as data, and the
  map has to be the same data the checks use.
* **Keep Keycloak as the role store, use Django only for resources.** This is
  "two sources of truth" with extra steps: the reconciliation code that caused
  the current pain would have to be written and maintained.
* **A single `roles` column on the user.** Loses per-organisation and per-project
  membership, which the API already exposes
  (`/projects/<id>/users`, `/organisations/<id>/members`).
* **A custom `Permission` model replacing `auth.Permission`.** Would divorce the
  RBAC from Django's admin and `has_perm`, and require re-implementing group
  assignment for no benefit — the registry is already the source of truth.

## Addendum — the role matrix (2026-04), superseded 2026-11

The three layers above were briefly extended so that *which roles grant a
permission* became database data, editable at
`/admin/core/permissiondefinition/matrix/`, with an `is_customised` flag making
such edits durable across `sync_roles`. **That mechanism has been removed**: the
matrix page and its save/restore actions are gone, along with the
`PermissionDefinition.roles` / `is_customised` fields, and `sync_roles` once
again *enforces* the registry rather than preserving edits.

This restores the boundary this ADR originally drew: the registry is the single
source for both halves of the mapping — which permissions exist **and** which
roles hold them — so there is no second truth to drift out of step. Custom
global roles survive in the Roles admin: they carry non-registry Django
permissions and appear in `/info/whoami`, but can no longer be granted an API
permission (the engine only consults the registry). See
[rbac.md](../rbac.md#roles-and-permissions-in-the-admin).
