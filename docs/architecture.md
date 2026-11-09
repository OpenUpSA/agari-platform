# Architecture

## Goals

1. **Fewer moving parts.** One Django image replaces the Flask API *and*
   Keycloak; the task queue lives in the database that was already there.
2. **The frontend does not change.** Paths, payloads, status codes and the
   permission/role mapping are a compatibility contract, pinned by tests that read the
   legacy source.
3. **Idiomatic Django.** Where the legacy design was hand-rolled (roles,
   permissions, the worker), the Django primitives are used instead — and the
   admin exposes the result so it stays auditable.
4. **Same infrastructure.** PostgreSQL, Elasticsearch and S3/MinIO are kept; the
   Helm chart deploys into the existing cluster shape.

## Components

```
                       ┌──────────────────────────────┐
   React SPA ─────────▶│  gunicorn  config.wsgi       │
   (unchanged)         │  DRF + Unfold admin          │
                       └───────────────┬──────────────┘
                                       │
        ┌──────────────────────┬───────┴────────┬─────────────────────┐
        ▼                      ▼                ▼                     ▼
  PostgreSQL            Elasticsearch      S3 / MinIO          SMTP / SendGrid
  (data + RBAC +        (isolate index)    (files, presigned   (invites, email
   django-tasks-db)                         URLs)               changes)
        ▲
        │ claims tasks (SKIP LOCKED)
        │
  ┌─────┴──────────────────────────┐
  │ manage.py agari_worker         │   default, submissions, search
  │ (same image as the web process)│
  └────────────────────────────────┘
```

Nothing else is required. There is no cache cluster, message broker or identity
provider to operate: PostgreSQL serves as database, session store, task queue
and lock manager, and JWTs are issued and verified by the application itself.

## Request lifecycle

1. **WSGI/ASGI** — `config.wsgi` (gunicorn, `gthread`) or `config.asgi`
   (uvicorn is an option; the views are synchronous).
2. **Middleware** (`MIDDLEWARE` in `config/settings/base.py`)
   * `WhiteNoiseMiddleware` serves the collected admin/DRF assets.
   * `CorsMiddleware` answers the SPA's pre-flight requests.
   * `RequestIDMiddleware` tags each request (and its log records) with an id.
   * `SlashCompatMiddleware` keeps the legacy tolerance for a missing trailing
     slash.
   * Security/session/CSRF middleware — CSRF applies to the browsable API and the
     admin, not to the JWT-authenticated JSON API.
3. **Authentication** (`DEFAULT_AUTHENTICATION_CLASSES`) — `AgariJWTAuthentication`
   (SimpleJWT, HS256 or RS256) first, then `SessionAuthentication` for the admin
   and the browsable API. A request without a usable credential is anonymous; it
   is *not* rejected here because several endpoints are public
   (`/info/health`, `GET /pathogens/`, `GET /projects/`, discovery).
4. **Authorisation** — every API view declares one of three things:
   `agari_permission(s)`, `authentication_required = True`, or `public = True`.
   `AgariPermission` (see [rbac.md](rbac.md)) evaluates the declaration against
   the `PermissionEngine` and raises `401`
   (`{"error": "No authorization header"}`) or `403`
   (`{"error": "Permission denied", "details": {...}}`). A view that declares
   nothing raises `500 MisconfiguredEndpoint`, and `manage.py check` catches it
   before deploy (`core.E004`/`core.E005`).
5. **View** — a plain DRF view per endpoint, thin: parse with a serializer, call a
   service function, render. Business rules live in `services.py` modules
   (`apps/submissions/services.py`, `apps/projects/services.py`,
   `apps/organisations/services.py`, `apps/invites/services.py`).
6. **Response** — `AgariJSONRenderer` keeps the legacy JSON shape (including
   `{"error": ...}` payloads and the timestamp formatting) and
   `apps/core/pagination.py` keeps the legacy list envelope and its query
   parameters.

## Apps

| App | Models | Responsibility |
| --- | --- | --- |
| `apps.core` | `RoleDefinition`, `PermissionDefinition` | Permission registry, RBAC engine, Django Group/Permission sync, base models, DRF plumbing, admin theme, health/whoami/permissions endpoints |
| `apps.accounts` | `User` | Email-as-username users, `is_system_admin`, JWT issuing/refreshing, Keycloak-compatible OIDC endpoints |
| `apps.organisations` | `Organisation`, `OrganisationMembership` | Organisations, members, ownership transfer |
| `apps.projects` | `Project`, `ProjectMembership` | Projects, membership, privacy/sharing policy, restoration |
| `apps.pathogens` | `Pathogen`, `Schema` | Pathogen catalogue and versioned sequence schemas (JSON Schema) |
| `apps.submissions` | `Submission`, `SubmissionFile`, `Isolate` | Upload, TSV/FASTA parsing, schema validation, sequence splitting, publish/unpublish |
| `apps.storage` | — | S3 client, object key scheme, presigned URLs (`apps/storage/s3.py`) |
| `apps.search` | — | Elasticsearch client, document building, indexing tasks, `/search` queries |
| `apps.invites` | `Invitation` | Single-use invitation tokens, accept/revoke, email templates |
| `apps.activity` | `ActivityLog` | Per-resource audit trail rendered by the SPA |
| `apps.jobs` | — | Legacy `/admin/jobs` and `/admin/stats` read models over the task queue |

### JSON fields in the admin

`JSONField`s are edited through `apps.core.widgets.JSONViewerWidget` rather than
a plain text area. It renders the document as a collapsible tree — typed values,
key filtering, and for JSON Schema documents the `properties` list with
`required`/optional flags and enum chips — and keeps the raw JSON one click
away. The tree, the toolbar and the (collapsed) text area are plain
server-rendered HTML; the stylesheet and script in `apps/core/static/core/` only
add the toolbar behaviour, so the field degrades to the text area on its own.
The text area stays the only form control, so saving is unaffected, and
documents over 512 KB skip the tree. `apps.pathogens.admin` enables it with
`formfield_overrides = {models.JSONField: {"widget": JSONViewerWidget}}`;
`User.preferences`/`attributes`, `Invitation.metadata` and the
`Submission`/`Isolate` error fields are the other candidates.

## Data model

```
User ──┬── OrganisationMembership ── Organisation ──┬── Project ── ProjectMembership ── User
       │                                            │
       └── Invitation (org/project/email/login)     └── Submission ──┬── SubmissionFile (TSV/FASTA)
                                                                     └── Isolate ── (Elasticsearch doc)
ActivityLog ── generic (resource_type, resource_id) ──▶ any of the above
```

* Every primary key is a UUID (`apps/core/models.py: UUIDModel`) except the
  membership and role/permission link tables, so ids are safe to expose and to
  shard on.
* `TimeStampedModel` provides `created_at`/`updated_at`. `SoftDeleteModel`
  provides `deleted_at`/`deleted_by`, used by `Organisation`, `Project`,
  `Pathogen` and `Isolate` — `Submission` is hard-deleted, matching the legacy
  behaviour.
* Each model has a `*QuerySet` with the filters the API needs (`.active()`,
  `.visible_to(user)`, `.pending()`), and managers default to excluding
  soft-deleted rows.
* Constraints are enforced in the database where the legacy service only checked
  in Python (unique membership per user/org/project, unique isolate name per
  submission, schema version per pathogen).

## Submissions workflow

```
upload (POST submissions2)                ┌─ error  (sequence problems, per isolate)
   │                                      │
   ▼                                      │
 draft/validating ── validate2 ──▶ validate_sequences ──┤
   │                                      │
   │                                      └─ validated ── publish2 ──▶ published ── unpublish2 ──▶ validated
   │
   ├── files2/<file>            download one uploaded file
   ├── overwrite                replace the uploaded file set
   └── isolates[/<isolate>]     listing, per-isolate sequence data, deletion
```

* Upload parses the submission file (TSV, or FASTA with `REQUIRE_FASTA_FILE`),
  writes it to S3 under a per-submission prefix, creates `SubmissionFile` and
  `Isolate` rows, and records an `ActivityLog` entry.
* `validate2` enqueues `validate_sequences` on the `submissions` queue. The task
  validates each isolate against the pathogen's schema, extracts sequences from
  the FASTA (splitting on header patterns), writes the derived files back to S3,
  and settles `Submission.status` to `validated` or leaves the failing isolates
  in `error`.
* `publish2`/`unpublish2` flip visibility and enqueue the Elasticsearch tasks;
  indexing is best-effort — the API never fails a publish because the search
  cluster is unavailable, it logs and returns success.
* `ALLOW_DUPLICATE_ISOLATE_IDS` and `REQUIRE_FASTA_FILE` preserve the legacy
  switches.

## Asynchronous work

`django-tasks-db` (Django 6.1's `django.tasks` API) stores tasks in the same
PostgreSQL database:

| Queue | Tasks |
| --- | --- |
| `default` | anything unlabelled (compatibility fallback) |
| `submissions` | `validate_sequences` |
| `search` | `index_isolates`, `update_project_visibility`, `delete_isolate_documents`, `delete_submission_documents` |

Run one worker per queue or a single worker for all of them:

```console
uv run manage.py agari_worker                      # every queue declared in TASKS
uv run manage.py agari_worker --queue-name submissions,search
```

Workers claim rows with `SELECT … FOR UPDATE SKIP LOCKED`, so scaling out is
safe; a task that raises is marked failed and visible in the admin
(*Tasks* section) with its traceback.

Every task function is decorated with `@task(...)`, and the canonical function is
re-exported as `<name>_now` for synchronous callers (tests, small deployments).
The indirection matters: `django-tasks-db` re-imports the recorded
`module.qualname` and requires it to *be* a `Task`.

## Storage

`apps/storage/s3.py` wraps boto3 with `django-storages` for the admin-uploaded
files and provides the API's own helpers:

* `object_key()` returns the legacy key shape (`<uuid>`) so existing objects
  remain addressable.
* Presigned URLs are signed against `OBJECT_STORAGE_PUBLIC_ENDPOINT` (the
  browser-reachable host) while the API talks to `OBJECT_STORAGE_ENDPOINT`
  (in-cluster). This is the single reason the storage configuration has two
  endpoints.

## Search

`apps/search/` owns the Elasticsearch client. `GET /search` translates the
legacy query parameters into an ES query; `POST /search/reindex[/<submission>]`
enqueues indexing. When `ELASTICSEARCH_URL` is unset or the cluster is
unreachable, search endpoints answer `503` with an explanation (not `500`), and
the rest of the API keeps working.

## Settings

`config/settings/` follows the 12-factor layout:

| Module | Purpose |
| --- | --- |
| `base.py` | everything shared; reads all environment variables through a `django-environ` schema, so every value has a documented default and a wrong type fails at startup |
| `dev.py` | `DEBUG`, wide-open CORS, public docs, console email |
| `prod.py` | fail-fast on `DJANGO_SECRET_KEY`/object storage, HTTPS/HSTS defaults, `ADMINS`, stronger logging |
| `test.py` | in-memory database-friendly overrides, locmem mailer, fast password hashing |

`config/jwt_keys.py` resolves the signing/verification keys and derives the JWKS
`kid` (RFC 7638 thumbprint) so the published key set can never disagree with the
signer.

## Testing strategy

| Area | File |
| --- | --- |
| Permission registry parity | `tests/test_permission_registry.py` |
| RBAC decision parity (60 cases) | `tests/test_rbac.py` |
| Group/permission sync | `tests/test_roles_sync.py` |
| Custom roles in the Roles admin, registry-only grants | `tests/test_roles_admin.py` |
| Legacy URL contract | `tests/test_url_contract.py` |
| Endpoint behaviour and payloads | `tests/test_platform_api.py` |
| Submission workflow | `tests/test_submissions_workflow.py` |
| Task queue semantics | `tests/test_task_queue.py` |
| Worker command | `tests/test_worker_command.py` |
| JWT/JWKS | `tests/test_jwt_keys.py` |
| OpenAPI completeness | `tests/test_openapi_schema.py` |
| Admin JSON viewer widget | `tests/test_json_viewer.py` |
| Admin bootstrap command | `tests/test_bootstrap_admin.py` |
| Deployment environment contract | `tests/test_settings_contract.py` |

`tests/test_url_contract.py` and `tests/test_permission_registry.py` read the
legacy checkout when it is available next to this project, so drift is caught
against the original source and not only against the frozen inventory.
