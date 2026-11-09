# Role based access control

RBAC is the foundation of the platform: the React client decides which buttons
to render from `GET /info/permissions` and `GET /info/whoami`, and every API
call is authorised against the same registry on the server. The design goal was
**byte-for-byte behavioural parity with the legacy `agari-folio/auth.py`**, but
expressed with Django's own primitives instead of Keycloak attributes. The one
addition is the `agari-service-account` role the OIDC compatibility layer needs
([service accounts](#service-accounts)); everything else is a port.

The pieces:

| Layer | Where | What it is |
| --- | --- | --- |
| Registry | [`apps/core/permissions.py`](../apps/core/permissions.py) | The 36 permissions and *which roles grant each one*. **The source of truth for the whole mapping** — grants are code, not data. A port of `agari-folio/permissions.py` plus the `agari-service-account` grant on `create_user` (see [service accounts](#service-accounts)). |
| Roles | [`apps/core/enums.py`](../apps/core/enums.py), membership rows | A role is a *membership*, not a token claim: `OrganisationMembership.role` / `ProjectMembership.role`, plus `User.is_system_admin`. Custom global roles are backed by an `auth.Group`. |
| Decision engine | [`apps/core/rbac.py`](../apps/core/rbac.py) | `PermissionEngine(user).check(permission, obj=None, organisation=None, project=None)` → `PermissionDecision` (granted + reason + audit trail). |
| HTTP enforcement | [`apps/core/drf.py`](../apps/core/drf.py) | `AgariPermission` + `AgariPermissionMixin`, driven by a declaration on each view. |
| Django integration | [`apps/core/roles.py`](../apps/core/roles.py), `manage.py sync_roles` | Mirrors the registry into `auth.Group` + `auth.Permission` rows so `user.has_perm()` works. The `system-admin` group additionally holds Django's per-model admin permissions, which no registry codename provides. |
| Introspection | `apps/core/views.py` | `/info/permissions`, `/info/permissions/meta`, `/info/permissions/check`, `/info/whoami`. |

## Roles

Roles keep their legacy identifiers because they appear in API payloads.

| Legacy identifier | Scope | Stored as |
| --- | --- | --- |
| `system-admin` | global | `User.is_system_admin = True` |
| `agari-org-owner` | organisation | `OrganisationMembership.role = "org-owner"` |
| `agari-org-admin` | organisation | `OrganisationMembership.role = "org-admin"` |
| `agari-org-contributor` | organisation | `OrganisationMembership.role = "org-contributor"` |
| `agari-org-viewer` | organisation | `OrganisationMembership.role = "org-viewer"` |
| `attr-project-admin` | project | `ProjectMembership.role = "project-admin"` |
| `attr-project-contributor` | project | `ProjectMembership.role = "project-contributor"` |
| `attr-project-viewer` | project | `ProjectMembership.role = "project-viewer"` |

The `attr-` prefix is a Keycloak artefact (the roles used to live in a user
attribute). It is preserved so that `/info/whoami` returns the strings the SPA
already maps over — the mapping lives in `Role.from_project_role()`.

`org-partial` is still accepted as an organisation role value for payload
compatibility (a project-only collaborator used to be tagged with it) but grants
nothing: project memberships cover that case.

`system-admin` is a bypass: step 1 of the evaluation grants it unconditionally.
This replaces Keycloak's `realm-management` superuser semantics and is why
`/projects/<id>/restore` and organisation deletion are system-admin only.

Besides the eight built-in roles, an administrator can add **custom global
roles** in the Roles admin (`/admin/core/roledefinition/`). Such a role is an
`auth.Group` with the same
name, so it is handed out by putting a user into that group (`User.is_system_admin`
is derived from group membership too). Organisation and project roles cannot be
created this way: their scope is decided by membership rows. A custom role
never holds an API permission — the engine only consults the registry — it
carries non-registry Django permissions (admin access) and appears in
`/info/whoami`.

### Service accounts

`authorization_code` signs a *person* in; `client_credentials` cannot, because a
machine client has no user row. The token endpoint therefore resolves one: the
first `client_credentials` request from a `client_id` creates a **service
account** — an ordinary `User` with `is_service_account=True`, the username
`service-account-<client_id>` and an address under `service-accounts.invalid` —
and every later request reuses it. It is a real identity with a real `sub`, which
is the whole point: `/users/` and every other endpoint authenticates it like any
other token holder.

`agari-service-account` is a global role like a custom one (it is backed by a
group), and it is what a fresh service account is granted. Its permissions come
from the registry like everything else — `create_user` is the only permission it
has by default, which is
exactly what the SPA's "send me a sign-in link" screen calls.
`KEYCLOAK_SERVICE_ACCOUNT_ROLE` renames the role, and
`KEYCLOAK_SERVICE_ACCOUNT_ROLES` overrides it per client
(`{"song": ["score-reader"]}`, i.e. `song=score-reader` in a `.env`).

Service accounts are excluded from `GET /users/` and the `POST /info/userid`
lookup, and cannot be sent a sign-in link: they exist to hold a token, not to log
in. Deleting one is safe — the next `client_credentials` request recreates it.

## The permission registry

`GET /info/permissions` returns exactly this mapping (`name -> [roles]`), in this
order. Scope is *derived*, never written down twice: a role list containing
project roles is project scoped, otherwise org roles make it organisation
scoped, otherwise it is global.

| Permission | Scope | Roles that grant it |
| --- | --- | --- |
| `system_admin_access` | global | `system-admin` |
| `create_user` | organisation | `system-admin`, `agari-org-owner`, `agari-org-admin`, `agari-service-account` |
| `manage_users` | organisation | `system-admin`, `agari-org-owner`, `agari-org-admin` |
| `view_users` | organisation | `system-admin`, `agari-org-owner`, `agari-org-admin` |
| `create_org` | global | `system-admin` |
| `delete_org` | global | `system-admin` |
| `manage_org_settings` | organisation | `system-admin`, `agari-org-owner`, `agari-org-admin` |
| `add_org_members` | organisation | `system-admin`, `agari-org-owner`, `agari-org-admin` |
| `remove_org_members` | organisation | `system-admin`, `agari-org-owner`, `agari-org-admin` |
| `change_org_member_roles` | organisation | `system-admin`, `agari-org-owner`, `agari-org-admin` |
| `view_org_members` | organisation | `system-admin`, `agari-org-owner`, `agari-org-admin` |
| `change_org_owner` | organisation | `system-admin`, `agari-org-owner` |
| `create_pathogen` | global | `system-admin` |
| `edit_pathogen` | global | `system-admin` |
| `delete_pathogen` | global | `system-admin` |
| `view_pathogens` | global | *everyone* (empty role list) |
| `create_project` | organisation | `system-admin`, `agari-org-owner`, `agari-org-admin` |
| `edit_projects` | organisation | `system-admin`, `agari-org-owner`, `agari-org-admin` |
| `delete_projects` | organisation | `system-admin`, `agari-org-owner`, `agari-org-admin` |
| `view_projects` | global | *everyone* (empty role list) |
| `view_project_users` | project | `system-admin`, `agari-org-owner`, `agari-org-admin`, `attr-project-admin` |
| `manage_project_users` | project | `system-admin`, `agari-org-owner`, `agari-org-admin`, `attr-project-admin` |
| `view_project_submissions` | project | `system-admin`, `agari-org-owner`, `agari-org-admin`, `agari-org-viewer`, `attr-project-admin`, `attr-project-contributor`, `attr-project-viewer` |
| `view_studies` | project | `system-admin`, `agari-org-owner`, `agari-org-admin`, `agari-org-contributor`, `agari-org-viewer`, `attr-project-admin`, `attr-project-contributor`, `attr-project-viewer` |
| `create_study` | project | `system-admin`, `agari-org-owner`, `agari-org-admin`, `attr-project-admin`, `attr-project-contributor` |
| `edit_study` | project | `system-admin`, `agari-org-owner`, `agari-org-admin`, `attr-project-admin`, `attr-project-contributor` |
| `delete_study` | project | `system-admin`, `agari-org-owner`, `agari-org-admin`, `attr-project-admin`, `attr-project-contributor` |
| `list_study_users` | project | `system-admin`, `agari-org-owner`, `agari-org-admin`, `attr-project-admin` |
| `manage_study_users` | project | `system-admin`, `agari-org-owner`, `agari-org-admin`, `attr-project-admin` |
| `submit_to_study` | project | `system-admin`, `agari-org-owner`, `agari-org-admin`, `agari-org-contributor`, `attr-project-admin`, `attr-project-contributor` |
| `upload_analysis` | project | `system-admin`, `agari-org-owner`, `agari-org-admin`, `agari-org-contributor`, `attr-project-admin`, `attr-project-contributor` |
| `upload_submission` | project | `system-admin`, `agari-org-owner`, `agari-org-admin`, `agari-org-contributor`, `attr-project-admin`, `attr-project-contributor` |
| `publish_submission` | project | `system-admin`, `agari-org-owner`, `agari-org-admin`, `agari-org-contributor`, `attr-project-admin`, `attr-project-contributor` |
| `unpublish_submission` | project | `system-admin`, `agari-org-owner`, `agari-org-admin`, `agari-org-contributor`, `attr-project-admin`, `attr-project-contributor` |
| `download_isolates` | project | `system-admin`, `agari-org-owner`, `agari-org-admin`, `agari-org-contributor`, `agari-org-viewer`, `attr-project-admin`, `attr-project-contributor`, `attr-project-viewer` |
| `view_activity_log` | project | `system-admin`, `agari-org-owner`, `agari-org-admin`, `attr-project-admin` |

`view_project_submissions` on a **public** project is additionally granted to any
authenticated user: the legacy service special-cased exactly that combination so
that a public study is browseable without an invitation. The set
(`PUBLIC_RESOURCE_PERMISSIONS`) is deliberately kept to one entry.

## Roles and permissions in the admin

There is no runtime editor for grants: which roles hold which permission is the
registry, changed by a deploy. The admin screens are for *review*, plus the one
thing that is still data — custom global roles:

| Screen | What it offers |
| --- | --- |
| Roles (`/admin/core/roledefinition/`) | The catalogue with scope, holder counts and how many registry permissions each role grants. Custom **global** roles are created here: a `core.RoleDefinition` plus an `auth.Group` of the same name, handed out like any other group. |
| Delete a role | Custom roles only, and only when nobody holds it. Built-in roles are named by the registry, and a role people still hold must not disappear out from under them — the confirmation page lists the reason when a deletion is refused. |
| Permissions (`/admin/core/permissiondefinition/`) | Read-only: name, derived scope and the roles that grant it, straight from the registry. |
| Groups (`/admin/auth/group/`) | The Django projection: which `auth.Permission` rows each role group holds. Catalogue groups are rewritten to the registry on every `migrate`. |
| Audit trail | Every add/delete lands in the Django admin log. |

Deliberate limits:

* **Grants are not editable anywhere in the admin.** Widening or narrowing a
  permission means editing `apps/core/permissions.py` and deploying (step 3
  below).
* **Custom roles grant no registry permission.** The engine only consults the
  registry, so a custom role can never contradict `has_perm()`; it exists to
  carry non-registry Django permissions (admin access) and to show up in
  `/info/whoami`.
* **Organisation and project roles come from membership rows**, which the
  organisation/project admin API owns.

### Registry versus database

`apps/core/permissions.py` is the source of truth for *which permissions exist*
**and** which roles grant them (`tests/test_permission_registry.py` pins all 36
names). `manage.py sync_roles` (also wired to `post_migrate`, so a deploy always
converges) reconciles the database with it:

* a permission or role row that does not exist yet is created;
* scopes and descriptions are corrected to match the code;
* the Django groups are then **enforced** to the registry (below).

The Django groups are a projection of the registry — `apply_registry_to_groups()`
gives every catalogue group exactly its registry grants (plus the model
permissions for `system-admin`), revoking anything else it holds, so
`user.has_perm("core.upload_submission")` and a scoped
`PermissionEngine.check("upload_submission", project=…)` never disagree. Custom
groups are the exception: their *non-registry* permissions are an operator's own
grant and are left alone — but a registry codename is always revoked from them,
because the engine would deny it anyway.

## Evaluation order

`PermissionEngine.check()` follows the legacy order exactly:

0. Unknown permission → **deny** (`manage.py check` fails the build first,
   `core.E001`).
1. A permission whose role list is empty is **public** → grant (this is what
   makes anonymous `GET /projects` work).
2. Anonymous callers → **deny** every other permission.
3. `system-admin` → **grant**.
4. `view_project_submissions` on a project whose `privacy` is `public` → grant to
   any authenticated user.
5. **Global roles**: the user needs to hold a required role whose scope is
   `global` — through its backing Django group, or as `system-admin`. Such a role
   has no organisation or project to be scoped to, so it grants everywhere.
6. **Organisation scope**: the user needs a membership row with one of the
   required org roles. When the check has a resource, the membership must be in
   the resource's organisation; for list endpoints (no resource) a membership in
   *any* organisation is enough. Organisations that are soft-deleted do not
   count.
7. **Project scope**: the user needs a membership row with one of the required
   project roles on the resource's project.
8. Otherwise **deny**.

The resource-to-scope walk is centralised in `rbac.resolve_organisation()` /
`resolve_project()`, which walk the object graph (`Submission →
project.organisation`, `Isolate → submission.project`, `SubmissionFile →
submission.project`, …) from a model instance. Passing an `Organisation` or
`Project` instance directly is treated as *the* scoped object — without that
special case an admin of organisation A would satisfy `manage_org_settings` for
organisation B. Callers that already know the scope can pass it explicitly
(`check(…, organisation=…, project=…)`); those arguments accept an instance or a
raw id.

Every decision carries its own audit trail, which is what
`POST /info/permissions/check` returns (`{"has_permission": bool, "details": {…}}`):

```json
{
  "permission_checked": "upload_submission",
  "checks_performed": ["system_admin_check", "org_role_check", "attribute_role_check"],
  "access_granted_by": "attribute:project-contributor",
  "reason": "User has project-specific role \"project-contributor\" for resource 30ee0ff6-…",
  "required_roles": [
    "system-admin", "agari-org-owner", "agari-org-admin",
    "agari-org-contributor", "attr-project-admin", "attr-project-contributor"
  ],
  "attribute_checks": [
    {"attribute_name": "project-admin", "resource_id": "30ee0ff6-…", "checked": true,
     "runtime_check": "not_found", "result": "not_found"},
    {"attribute_name": "project-contributor", "resource_id": "30ee0ff6-…", "checked": true,
     "runtime_check": "found"}
  ]
}
```

A denial looks the same, without `access_granted_by` and with a reason that names
the required roles. `authentication_check` appears in `checks_performed` only for
anonymous callers, and `public_project_check` when the implicit public-project
rule was evaluated.

## HTTP enforcement

Every API view must declare how it is guarded. There are three declarations, and
`AgariPermissionMixin` (or an explicit `permission_classes`) installs
`AgariPermission` so the declaration is always enforced:

```python
class ProjectDetailView(AgariPermissionMixin, APIView):
    # 1) A registry permission, optionally per HTTP method.
    agari_permissions = {"PUT": "edit_projects", "DELETE": "delete_projects"}


class SessionView(AgariPermissionMixin, APIView):
    # 2) Any authenticated caller.
    authentication_required = True


class PathogenListView(AgariPermissionMixin, APIView):
    # 3) Explicitly open (matches the legacy routes with no decorator).
    public = True
```

For finer rules a view can scope the check itself:

```python
class SubmissionPublishView(AgariPermissionMixin, APIView):
    agari_permission = "publish_submission"

    def get_permission_object(self):  # or get_permission_organisation()/project()
        return self.get_submission()  # the engine walks to project.organisation
```

`view.enforce_permission(request, obj, "some_permission")` performs an extra,
scoped check inside a handler (for example when a body field names a different
project than the URL).

Failure shapes are part of the contract:

| Situation | Status | Body |
| --- | --- | --- |
| No credential and the permission is not granted anonymously | `401` | `{"error": "No authorization header"}` |
| Authenticated but not allowed | `403` | `{"error": "Permission denied", "details": {…audit trail…}}` |
| View declares nothing | `500` | `MisconfiguredEndpoint` — caught by `manage.py check` (`core.E004`/`core.E005`) |

## Django integration

`manage.py sync_roles` (idempotent, also wired to `post_migrate`, and run by the
Helm hook Job) mirrors the registry's defaults into the database:

* one `auth.Group` per role, named with the legacy identifier,
* one `core.RoleDefinition` per role (scope, description, `is_system`, → `Group`),
* one `core.PermissionDefinition` per registry entry, with `roles` M2M and a
  linked `auth.Permission` whose codename is the registry name,

so `user.has_perm("core.create_project")` is true for exactly the users the
registry says it is (they are group members), the admin can show the roles and
permissions under *Access control*, and Unfold can gate its own sidebar with
ordinary Django checks.

Model permissions are the one thing the registry cannot express. Django's admin
never evaluates `core.create_project`; it asks for the per-model permissions
Django creates for every model (`accounts.view_user`, `projects.change_project`,
…). The `system-admin` group therefore also receives every permission belonging
to the platform's own apps, the apps an administrator operates (the task queue),
and `auth.view_group` / `auth.change_group`
(`apps.core.roles.admin_model_permission_ids`), which is what lets a
bootstrapped, **non-superuser** administrator use `/admin/`. Scoped roles stay
registry-only on purpose: their reach is per organisation/project and is decided
by the engine, so they must not pick up blanket model access.

`sync_roles` is not just additive: it also **revokes** anything a catalogue
role group holds that the registry does not grant. Editing those group
permissions by hand in the admin (or in a data migration) therefore does not
survive the next `migrate`/deploy — the change belongs in
`apps/core/permissions.py`. Custom groups keep the permissions an operator
granted them, as long as they are not registry codenames.

Two layers, deliberately:

* **Group/permission rows** answer "does this user hold this permission
  *somewhere*" — that is what Django, the admin and the sidebar need.
* **`PermissionEngine`** answers "does this user hold it *for this project*" —
  the scoped question the API asks. Group membership alone is never enough for a
  project-scoped decision.

Administrators can therefore be granted extra global permissions by adding a user
to the matching group; which permissions a catalogue role holds is decided in
`apps/core/permissions.py` and applied by `sync_roles`, while a *custom* group's
(non-registry) permissions are edited directly in the Groups admin.

The first administrator is not created by hand:

```console
# creates the account, or promotes the existing one (idempotent)
AGARI_ADMIN_PASSWORD=change-me manage.py bootstrap_admin --email you@example.org
```

It sets `is_staff` and the `system-admin` group, which is how a staff account
reaches `/admin/` without being a superuser. The Helm migrate hook and the
Compose `migrate` service run the same command when `bootstrap.adminEmail` /
`AGARI_ADMIN_EMAIL` is set — see [deployment.md](deployment.md).

## Adding or changing a permission

1. Add (or edit) the entry in `apps/core/permissions.py`. Keep the name
   snake_case; it becomes a URL-facing string **and** a Django codename.
2. Run `uv run manage.py check` — `core.E001`/`E002`/`E003`/`W001`/`W002` verify
   the registry (known roles, no duplicates, derivable scope) and `core.E004`/
   `E005` verify that every API view still declares access.
3. `uv run manage.py sync_roles` to create the group/permission rows and apply
   the grants (automatic after `migrate`). Granting an existing permission to a
   different role is the same kind of change: edit its role list in the registry
   and deploy — there is no runtime grant editor.
4. Declare it on the view(s) and scope the check (`get_permission_object()`).
5. Extend the tests:
   * `tests/test_permission_registry.py` — the frozen registry (this test fails
     until the registry matches the legacy map, so a coordinated frontend change
     is required before adding a *new* name);
   * `tests/test_rbac.py` — a parametrised allow/deny case per role,
   * `tests/test_platform_api.py` — an HTTP-level allow/deny case.
6. If the SPA needs to know about it, it reads `GET /info/permissions` — no
   frontend release is needed for a *role list* change, only for a *new
   permission name* being consumed.

Never rename or delete a registry entry that the frontend uses: the client keys
off these exact strings, and `/info/permissions` is a frozen contract
(`tests/test_permission_registry.py` pins all 36 names).

## Verifying access

```console
# What can I do, and with which roles?
curl -s localhost:8000/info/permissions -H "Authorization: Bearer $TOKEN" | jq

# Why was I allowed/denied? (resource_type: project, organisation, submission,
# isolate, pathogen or schema)
curl -s -X POST localhost:8000/info/permissions/check \
     -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
     -d '{"permission": "upload_submission", "resource_type": "project", "resource_id": "…"}' | jq

# Who am I (roles, attributes, system-admin flag)?
curl -s localhost:8000/info/whoami -H "Authorization: Bearer $TOKEN" | jq
```

## Parity notes

Documented, intentional differences from the Keycloak-era behaviour:

* **No realm roles in the token.** The legacy frontend read roles from the JWT's
  `realm_access`/attributes. `/info/whoami` still returns them in the legacy
  shape, derived from the database, so the SPA keeps working — but a token alone
  no longer carries the role list. Clients that need it call `/info/whoami`.
* **Frontend changes** are not required for anything on this page. The whole
  point of the registry port is that the SPA's own permission checks keep
  producing the same answers.
* `/projects` and `/organisations` listing is **scoped** to what the caller may
  see, where the legacy service returned everything to any authenticated user
  (see [deviations.md](deviations.md)).
* Empty role lists still mean "held by everyone, including anonymous callers",
  exactly as before.
