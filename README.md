# AGARI platform

The AGARI API: a Django application that replaces the legacy `agari-folio`
(Flask + Flask-RESTX) service **and** Keycloak, while keeping the React
frontend, Elasticsearch, S3/MinIO storage and the sequence-splitting workload
working unchanged.

```
React SPA ──▶ Django (DRF + Unfold) ──▶ PostgreSQL
                    │  │  └──▶ Elasticsearch   (search + reindex)
                    │  └─────▶ S3 / MinIO      (submission files, presigned URLs)
                    └────────▶ django-tasks-db worker (splitting, reindex, email)
```

Everything that used to span three services (Flask API, Keycloak realm, Celery
worker) now runs from **one image** in **one database**:

| Before | Now |
| --- | --- |
| `agari-folio` Flask API (3 750-line `app.py`) | Django project, one app per domain (`apps/*`) |
| Keycloak realm + `keycloak-db` | `apps/accounts` — Django users, JWT (SimpleJWT) and a Keycloak-compatible OIDC surface |
| Celery/`maestro` worker | `django-tasks-db` in PostgreSQL + `manage.py agari_worker` |
| Hand-rolled RBAC in `auth.py` | `apps/core` permission registry + membership rows, mirrored into Django Groups/Permissions, with [custom roles managed in the admin](docs/rbac.md#roles-and-permissions-in-the-admin) |
| Flask-RESTX route decorators | DRF views with the *same* paths and payloads, pinned by tests |

The HTTP surface is a compatibility contract: the React client is unchanged, so
every legacy endpoint keeps its path, its payload and its status codes.
[`tests/test_url_contract.py`](tests/test_url_contract.py) reads `agari-folio/app.py`
and fails if a single legacy route stops resolving.

## Quick start

Requirements: Python 3.13, [uv](https://docs.astral.sh/uv/), PostgreSQL 15 or
newer and (for search) Elasticsearch. For a full local stack including MinIO,
use Docker Compose.

```console
uv sync --all-groups                       # create .venv from uv.lock
cp .env.example .env                       # every value has a working default
uv run manage.py migrate                   # also syncs the RBAC groups
uv run manage.py bootstrap_admin --email me@example.org   # Unfold admin + system-admin role
uv run manage.py runserver                 # http://localhost:8000/
```

Docker Compose (Django + PostgreSQL + MinIO + Elasticsearch + worker):

```console
cd deploy/docker
AGARI_ADMIN_EMAIL=me@example.org AGARI_ADMIN_PASSWORD=change-me docker compose up --build
```

The `migrate` service creates the administrator, so nothing else is needed;
without `AGARI_ADMIN_EMAIL` you can run it afterwards with
`docker compose run --rm web python manage.py bootstrap_admin --email me@example.org`.

Useful entry points:

| URL | What it is |
| --- | --- |
| `/admin/` | Unfold admin (users, organisations, projects, roles & permissions) |
| `/docs/`, `/redoc/`, `/api/schema/` | OpenAPI 3 schema and UIs (`AGARI_PUBLIC_DOCS` in production) |
| `/info/health`, `/info/health/db` | health endpoints used by the chart probes |
| `/info/permissions`, `/info/whoami` | the permission → roles mapping and the caller's roles |
| `/protocol/openid-connect/token`, `/.well-known/openid-configuration` | Keycloak-compatible login (no realm segment) |

## Development

```console
uv run pytest                     # 461 tests: RBAC, URL contract, workflows, JWT, chart
uv run ruff check && uv run ruff format --check
uv run manage.py check            # includes the AGARI RBAC/URL checks
uv run manage.py check --deploy   # production settings
uv run manage.py agari_worker --queue-name submissions,search
```

The test suite is the specification: `tests/test_rbac.py` and
`tests/test_permission_registry.py` pin the RBAC behaviour against the legacy
`auth.py`, `tests/test_platform_api.py` pins the endpoint payloads, and
`tests/test_settings_contract.py` pins the deployment environment contract.

## Documentation

* [docs/architecture.md](docs/architecture.md) — components, data model, request lifecycle.
* [docs/rbac.md](docs/rbac.md) — the permission registry, roles, scopes, the admin screens and how to add a permission.
* [docs/api-compatibility.md](docs/api-compatibility.md) — endpoint inventory, legacy endpoint mapping.
* [docs/deployment.md](docs/deployment.md) — image, Helm chart, environment variables, RS256, backups.
* [docs/deviations.md](docs/deviations.md) — every intentional difference from the legacy system.
* [docs/adr/](docs/adr) — decisions and their rationale.

## Repository layout

```
config/                settings (base/dev/prod/test), urls, wsgi, asgi, jwt_keys
apps/core/             RBAC registry + engine, admin theme, DRF plumbing, health/whoami
apps/accounts/         users, JWT, Keycloak-compatible OIDC endpoints
apps/organisations/    organisations + memberships
apps/projects/         projects + memberships
apps/pathogens/        pathogens and sequence schemas (JSON Schema validation)
apps/submissions/      submissions, files, isolates, TSV/FASTA handling, workflows
apps/storage/          S3 keys and presigned URLs
apps/search/           Elasticsearch client, indexing, reindex tasks
apps/invites/          invitation tokens and email templates
apps/activity/         activity log
apps/jobs/             legacy /admin/jobs + /admin/stats compatibility views
deploy/docker/         local full stack (compose)
deploy/helm/agari/     Kubernetes chart (see its own README)
tests/                 compatibility + RBAC test suite
```
