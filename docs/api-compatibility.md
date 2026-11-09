# API compatibility

`agari-folio` is gone, but the **HTTP contract is frozen**: the React client is
deployed unchanged and every URL it calls must keep resolving with the same
method, the same body and the same response shape. Django serves the same paths
at the same place — the site root, with no `/api` prefix — so `VITE_API_URL`
does not change.

Three things protect that contract:

| Guard | File | What it fails on |
| --- | --- | --- |
| Legacy route sweep | [`tests/test_url_contract.py`](../tests/test_url_contract.py) | Re-reads `agari-folio/app.py` (next to this project in the monorepo), asserts every `@<ns>.route(…)` still resolves, and asserts the same set is in `FROZEN_PATHS` so a rename fails even when the legacy source is absent. |
| HTTP behaviour | [`tests/test_platform_api.py`](../tests/test_platform_api.py) | Real requests through DRF: status codes, payload keys, permission denials, pagination envelopes. |
| OpenAPI | [`tests/test_openapi_schema.py`](../tests/test_openapi_schema.py) | `drf-spectacular` must describe every frozen path, with no warnings. |

Trailing slashes are tolerated in both directions: the legacy collection routes
were reachable as `/projects` and `/projects/`, and `SlashCompatMiddleware`
rewrites the slashless form in place for body-carrying methods (a `301` would
drop a POST body).

## Route by route

`Legacy guard` is what `agari-folio/app.py` actually enforced per method:

* `` `name` `` — `@require_permission("name")`.
* `` `require_auth` `` — token required, no permission decorator (handlers that
  then checked roles in the body).
* **unprotected** — no decorator at all, i.e. the legacy route was reachable
  without credentials. Most of these were read paths whose handler happened to
  fetch the caller from the token afterwards; the invite listings were simply
  open (see [deviations.md](deviations.md)).
* `—` — the method did not exist in Flask; this project only ever *adds* verbs.

`Django guard` is the declaration on the DRF view (`agari_permissions`,
`agari_permission`, `authentication_required` or `public`) *plus* whatever the
handler enforces for finer rules — e.g. `UserDetailView` is
`authentication_required` at the view level and then allows self-edits while
requiring `manage_users` for cross-user writes.

| Legacy route | Method | Legacy guard | Django view | Django guard |
| --- | --- | --- | --- | --- |
| `/activity-log/<string:resource_id>` | GET | `require_auth` | `ActivityLogView` | `view_activity_log` |
| `/admin/jobs` | GET | `system_admin_access` | `AdminJobListView` | `system_admin_access` |
| `/admin/jobs/<string:job_id>` | DELETE | — | `AdminJobDetailView` | `system_admin_access` |
| `/admin/jobs/<string:job_id>` | GET | `system_admin_access` | `AdminJobDetailView` | `system_admin_access` |
| `/admin/jobs/<string:job_id>` | POST | — | `AdminJobDetailView` | `system_admin_access` |
| `/admin/stats` | GET | `system_admin_access` | `AdminStatsView` | `system_admin_access` |
| `/download/isolates` | POST | `require_auth` | `DownloadIsolatesView` | `authentication_required` |
| `/download/query` | POST | `require_auth` | `DownloadQueryView` | `authentication_required` |
| `/info/health` | GET | **unprotected** | `HealthView` | public |
| `/info/health/db` | GET | **unprotected** | `DatabaseHealthView` | public |
| `/info/permissions` | GET | `require_auth` | `PermissionsView` | `authentication_required` |
| `/info/permissions/check` | POST | `require_auth` | `PermissionsCheckView` | `authentication_required` |
| `/info/userid` | POST | **unprotected** | `UserIDByEmailView` | public |
| `/info/whoami` | GET | `require_auth` | `WhoAmIView` | `authentication_required` |
| `/invites/email/<string:token>/confirm` | POST | **unprotected** | `EmailChangeConfirmView` | public |
| `/invites/organisation/<string:org_id>` | DELETE | **unprotected** | `OrganisationInviteView` | `remove_org_members` |
| `/invites/organisation/<string:org_id>` | GET | **unprotected** | `OrganisationInviteView` | `view_org_members` |
| `/invites/organisation/<string:token>/accept` | POST | **unprotected** | `OrganisationInviteAcceptView` | public |
| `/invites/project/<string:project_id>` | DELETE | **unprotected** | `ProjectInviteView` | `manage_project_users` |
| `/invites/project/<string:project_id>` | GET | **unprotected** | `ProjectInviteView` | `view_project_users` |
| `/invites/project/<string:token>/accept` | POST | **unprotected** | `ProjectInviteAcceptView` | public |
| `/organisations/` | GET | `require_auth` | `OrganisationListCreateView` | `authentication_required` |
| `/organisations/` | POST | `create_org` | `OrganisationListCreateView` | `create_org` |
| `/organisations/members` | DELETE | `remove_org_members` | `OrganisationMemberRemovalView` | `remove_org_members` |
| `/organisations/<string:org_id>` | DELETE | `delete_org` | `OrganisationDetailView` | `delete_org` |
| `/organisations/<string:org_id>` | GET | **unprotected** | `OrganisationDetailView` | public |
| `/organisations/<string:org_id>` | PUT | `manage_org_settings` | `OrganisationDetailView` | `manage_org_settings` |
| `/organisations/<string:org_id>/members` | GET | `view_org_members` | `OrganisationMemberView` | `view_org_members` |
| `/organisations/<string:org_id>/members` | POST | `add_org_members` | `OrganisationMemberView` | `add_org_members` |
| `/organisations/<string:org_id>/owner` | POST | `change_org_owner` | `OrganisationOwnerView` | `change_org_owner` |
| `/pathogens/` | GET | **unprotected** | `PathogenListCreateView` | public |
| `/pathogens/` | POST | `create_pathogen` | `PathogenListCreateView` | `create_pathogen` |
| `/pathogens/<string:pathogen_id>` | DELETE | `create_pathogen` | `PathogenDetailView` | `create_pathogen` |
| `/pathogens/<string:pathogen_id>` | GET | **unprotected** | `PathogenDetailView` | public |
| `/pathogens/<string:pathogen_id>` | PUT | `create_pathogen` | `PathogenDetailView` | `create_pathogen` |
| `/pathogens/<string:pathogen_id>/restore` | POST | `create_pathogen` | `PathogenRestoreView` | `create_pathogen` |
| `/projects/` | GET | **unprotected** | `ProjectListCreateView` | public |
| `/projects/` | POST | `create_project` | `ProjectListCreateView` | `create_project` |
| `/projects/<string:project_id>` | DELETE | `delete_projects` | `ProjectDetailView` | `delete_projects` |
| `/projects/<string:project_id>` | GET | **unprotected** | `ProjectDetailView` | public |
| `/projects/<string:project_id>` | PUT | `edit_projects` | `ProjectDetailView` | `edit_projects` |
| `/projects/<string:project_id>/restore` | POST | `create_projects` | `ProjectRestoreView` | `system_admin_access` |
| `/projects/<string:project_id>/submissions/<string:submission_id>/files2/<string:file_id>` | DELETE | `upload_submission` | `ProjectSubmissionFileView` | `upload_submission` |
| `/projects/<string:project_id>/submissions/<string:submission_id>/isolates` | GET | `view_project_submissions` | `ProjectSubmissionIsolateListView` | `view_project_submissions` |
| `/projects/<string:project_id>/submissions/<string:submission_id>/isolates/<string:isolate_id>` | GET | `view_project_submissions` | `ProjectSubmissionIsolateDetailView` | `view_project_submissions` |
| `/projects/<string:project_id>/submissions/<string:submission_id>/overwrite` | POST | `upload_submission` | `ProjectSubmissionOverwriteView` | `upload_submission` |
| `/projects/<string:project_id>/submissions/<string:submission_id>/publish2` | POST | `publish_submission` | `ProjectSubmissionPublishView` | `publish_submission` |
| `/projects/<string:project_id>/submissions/<string:submission_id>/unpublish2` | POST | `publish_submission` | `ProjectSubmissionUnpublishView` | `publish_submission` |
| `/projects/<string:project_id>/submissions/<string:submission_id>/upload2` | POST | `upload_submission` | `ProjectSubmissionUploadView` | `upload_submission` |
| `/projects/<string:project_id>/submissions/<string:submission_id>/validate2` | GET | `upload_submission` | `ProjectSubmissionValidateView` | `upload_submission` |
| `/projects/<string:project_id>/submissions/<string:submission_id>/validate2` | POST | `upload_submission` | `ProjectSubmissionValidateView` | `upload_submission` |
| `/projects/<string:project_id>/submissions2` | GET | `view_project_submissions` | `ProjectSubmissionListView` | `view_project_submissions` |
| `/projects/<string:project_id>/submissions2` | POST | `upload_submission` | `ProjectSubmissionListView` | `upload_submission` |
| `/projects/<string:project_id>/submissions2/<string:submission_id>` | DELETE | `upload_submission` | `ProjectSubmissionDetailView` | `upload_submission` |
| `/projects/<string:project_id>/submissions2/<string:submission_id>` | GET | `view_project_submissions` | `ProjectSubmissionDetailView` | `view_project_submissions` |
| `/projects/<string:project_id>/submissions2/<string:submission_id>` | PUT | `upload_submission` | `ProjectSubmissionDetailView` | `upload_submission` |
| `/projects/<string:project_id>/users` | GET | `view_project_users` | `ProjectUsersView` | `view_project_users` |
| `/projects/<string:project_id>/users` | POST | `manage_project_users` | `ProjectUsersView` | `manage_project_users` |
| `/projects/<string:project_id>/users/<string:user_id>` | DELETE | `manage_project_users` | `ProjectUserDetailView` | `manage_project_users` |
| `/schemas/` | GET | **unprotected** | `SchemaListCreateView` | public |
| `/schemas/` | POST | `create_pathogen` | `SchemaListCreateView` | `create_pathogen` |
| `/schemas/<string:schema_id>` | GET | **unprotected** | `SchemaDetailView` | public |
| `/search/` | POST | `require_auth` | `SearchView` | `authentication_required` |
| `/search/reindex` | POST | `system_admin_access` | `ReindexView` | `system_admin_access` |
| `/users/` | GET | `system_admin_access` | `UserListCreateView` | `system_admin_access` |
| `/users/` | POST | `create_user` | `UserListCreateView` | `create_user` |
| `/users/email` | PUT | `require_auth` | `UserEmailChangeView` | `authentication_required` |
| `/users/refresh-token` | POST | **unprotected** | `TokenRefreshView` | public |
| `/users/<string:user_id>` | DELETE | `manage_users` | `UserDetailView` | `authentication_required` |
| `/users/<string:user_id>` | GET | `require_auth` | `UserDetailView` | `authentication_required` |
| `/users/<string:user_id>` | POST | `manage_users` | `UserDetailView` | `authentication_required` |
| `/users/<string:user_id>` | PUT | `require_auth` | `UserDetailView` | `authentication_required` |
| `/users/<string:user_id>/hard-delete` | DELETE | `manage_users` | `UserHardDeleteView` | `manage_users` |

## Response envelope

### Errors

Every failure keeps the legacy `{"error": …}` shape; permission denials add the
audit trail under `details`:

```json
{"error": "Permission denied",
 "details": {"permission_checked": "upload_submission", "checks_performed": ["system_admin_check", "org_role_check"],
             "reason": "User does not hold any of the required roles (\"…\") for this resource",
             "required_roles": ["system-admin", "agari-org-owner"]}}
```

| Status | When | Notes |
| --- | --- | --- |
| `400` | Validation, missing body, bad `page`/`limit`, unknown `resource_type` | `{"error": …}` (plus `errors` from serializers) |
| `401` | Missing/expired credential | `{"error": "No authorization header"}` / `{"error": "Token is invalid or expired"}` |
| `403` | Authenticated but not permitted | `{"error": "Permission denied", "details": {…}}` |
| `404` | Unknown id, or a non-UUID id in a UUID route | Flask returned a 500/empty body here |
| `409` | Conflicts: duplicate membership, duplicate isolate id (unless `ALLOW_DUPLICATE_ISOLATE_IDS`) | |
| `422` | JSON Schema failures on a TSV row / FASTA mismatch | `validate2` reports them per isolate as well |
| `500` | Unexpected error (logged with the request id) | |
| `503` | Elasticsearch is not configured/reachable | Legacy raised a 500; see [deviations.md](deviations.md) |

### Pagination

Collection endpoints return the legacy envelope, verbatim, with
`page` defaulting to `1` and `limit` clamped to `100`:

```json
{"projects": [ … ],
 "pagination": {"page": 1, "limit": 20, "total_count": 42,
                "total_pages": 3, "has_next": true, "has_prev": false},
 "filters": {"organisation_id": null, "pathogen_id": null, "search": null}}
```

An out-of-range page is an empty list, not a `404` — a legacy behaviour that is
pinned by [`tests/test_pagination.py`](../tests/test_pagination.py).

### Values

* Ids are UUID strings.
* Timestamps are the legacy `str()` form (`"2026-10-03 10:08:33"`, UTC, no
  offset) — see [`apps/core/renderers.py`](../apps/core/renderers.py).
* Booleans/`null` are real JSON values (`true`, `null`), not strings.
* `deleted_at` is `null` unless the row is soft-deleted.

## Authentication

`Authorization: Bearer <access token>` on everything that needs credentials. The
tokens come from either of two equivalent surfaces:

| Endpoint | Body | Response |
| --- | --- | --- |
| `POST /users/token` | `{"email": …, "password": …}` | `{"access_token", "refresh_token", "token_type", "expires_in", "id_token"}` |
| `POST /users/refresh-token` | `{"refresh_token": …}` | same shape |
| `POST /protocol/openid-connect/token` | OAuth2 form: `grant_type=password` (`username`, `password`, `client_id`), `refresh_token`, `client_credentials` (`client_id`), or `authorization_code` (`code`, `client_id`) | Keycloak's token response (`access_token`, `expires_in`, `refresh_expires_in`, `refresh_token`, `token_type`, `id_token`, `scope`) |

The OIDC surface is Keycloak-shaped on purpose, but it lives at the site root
(whoever wanted a Keycloak install wanted *no* realm in the URL): the SPA's OIDC
client points at `<base>` and needs `.well-known/openid-configuration`,
`protocol/openid-connect/{token,userinfo,certs,token/introspect}`, `logout` and
`magic-link` to answer. Anything else under those prefixes returns a JSON
`404`-shaped error instead of Keycloak's HTML. See
[deviations.md](deviations.md) for the HS256-vs-RS256 difference.

`client_credentials` and `authorization_code` are the two grants the SPA's login
screen needs: the first signs a machine client in as its **service account** (a
real user row, hidden from `/users/` and `/info/userid`), the second exchanges
the `code` that the emailed sign-in link carries. Both are documented in
[deviations.md](deviations.md#19-the-openid-surface-is-a-compatibility-layer) and
[rbac.md](rbac.md).

`X-User-Id` impersonation is available for smoke tests and admin tooling but is
**off by default** (`AGARI_ALLOW_USER_ID_HEADER`).

## Endpoint notes

* **`/info/*`** — `health`, `health/db`, `permissions`, `permissions/meta`,
  `permissions/check` (POST, body
  `{"permission", "resource_type", "resource_id"}`), `whoami`, `userid` (POST,
  `{"email": …}`). `/info/permissions` returns the registry exactly as before;
  `permissions/meta` is additive.
* **`/users/*`** — list create uses `system_admin_access` for GET and
  `create_user` for POST; `/users/<id>` allows self-view/self-edit and requires
  `manage_users` for cross-user writes; `hard-delete` requires `manage_users`.
* **`/organisations/*`** — listing is scoped to the caller's organisations
  (see [deviations.md](deviations.md)); membership changes are audited in
  `ActivityLog`.
* **`/projects/*`** — listing is public **and** scoped: anonymous or
  otherwise-unrelated callers only see projects whose `privacy` is `public`.
  `submissions2` hides drafts from viewers (owners/admins see them) — see
  [deviations.md](deviations.md).
* **Submissions** — `upload`/`upload2` take `multipart/form-data` with a `file`
  field; `validate2` accepts `GET` (re-check status) and `POST` (start
  validation, dispatching the `submissions` queue task); `publish2` /
  `unpublish2` flip visibility and re-index into Elasticsearch;
  `files2/<file_id>` (DELETE) removes an uploaded artefact.
* **`/download/*`** — POST with `{"isolates": [...id]}` (or a raw query for
  `/download/query`); only `published` isolates with an `object_id` are
  returned, and permissions are re-checked per isolate.
* **`/search/*`** — `POST /search/` proxies the caller's query to
  Elasticsearch (published documents only); `/search/reindex` (all) and
  `/search/reindex/<submission_id>` are `system_admin_access` and enqueue
  `search`-queue tasks.
* **`/invites/*`** — listing/`DELETE` now require the same permissions as the
  member they manage; the `accept` routes are public (the token *is* the
  credential) and single-use, with a 14-day TTL.
* **`/activity-log/<resource_id>`** — requires `view_activity_log`; the legacy
  route only required a token.
* **`/admin/*`** — `stats` and `jobs` keep their legacy JSON shape and
  `system_admin_access`; `admin/jobs/<id>` adds `POST`/`DELETE` for retry and
  cancellation. `admin/` itself is the Unfold UI. Unlike the legacy service these
  three routes can be switched off (`AGARI_EXPOSE_ADMIN_API=false`,
  `config.behaviour.exposeAdminApi=false`); they are on by default because the
  dashboard calls them.

## Added endpoints

Nothing was removed. These are additive:

* `/users/token`, `/users/password`, `/users/<id>/roles`
* `/info/permissions/meta`
* `/invites/login/<token>/accept`
* `/invites/project/<project_id>/<user_id>`, `/invites/organisation/<org_id>/<user_id>`
* `/projects/<project_id>/members/<user_id>`,
  `/organisations/<org_id>/members/<user_id>`
* `/search/reindex/<submission_id>`
* the whole Keycloak-compatible OIDC surface at the root of the site:
  `/.well-known/openid-configuration`, `/protocol/openid-connect/*`, `/magic-link`
* `/docs/`, `/redoc/`, `/api/schema/` (OpenAPI, when `AGARI_PUBLIC_DOCS`)
* `/admin/` (Unfold), `/admin/search/`

## Frontend checklist

The SPA keeps working as-is. Two things are worth confirming during rollout:

1. If it reads roles from the JWT (`realm_access.roles` / Keycloak attributes),
   switch to `GET /info/whoami` — a token no longer carries the role list.
   `/info/whoami` returns the legacy payload, derived from the database.
2. If it calls Keycloak directly at a *different* host than the API, point that
   base URL at `<api-base>` itself: there is no realm segment any more, and
   `.well-known/openid-configuration` advertises the API's own issuer
   (`SITE_URL`).
