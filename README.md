# AGARI platform

The AGARI API: a Django application serving the React frontend — accounts and
login, organisations and projects, pathogen schemas, submission upload /
validation / publish, and Elasticsearch-backed search.

```
React SPA ──▶ Django (DRF + Unfold) ──▶ PostgreSQL
                    │  │  └──▶ Elasticsearch   (search + reindex)
                    │  └─────▶ S3 / MinIO      (submission files, presigned URLs)
                    └────────▶ django-tasks-db worker (splitting, reindex, email)
```

One image, one database:

* **`apps/*`** — one Django app per domain: accounts, organisations, projects,
  pathogens, submissions, storage, search, invites, activity, jobs.
* **Auth** — Django users with JWT (SimpleJWT) behind a Keycloak-compatible OIDC
  surface (`/protocol/openid-connect/*`), so existing clients need no changes.
* **RBAC** — the permission registry in `apps/core`, evaluated against
  organisation/project membership rows and mirrored into Django Groups for the
  admin (`manage.py sync_roles` runs on every migrate).
* **Work** — `django-tasks-db` in PostgreSQL, drained by `manage.py agari_worker`
  (sequence splitting, reindexing, email).
* **Storage** — S3/MinIO through presigned URLs; uploads never pass through
  Django.

The HTTP surface is a contract: paths, payloads and status codes are pinned by
[`tests/test_url_contract.py`](tests/test_url_contract.py) — every legacy path
is frozen into that file as `LEGACY_ROUTES` — and `tests/test_platform_api.py`.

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
AGARI_ADMIN_EMAIL=me@example.org docker compose up --build
```

The `migrate` service creates the administrator, so nothing else is needed;
without `AGARI_ADMIN_EMAIL` you can run it afterwards with
`docker compose run --rm web python manage.py bootstrap_admin --email me@example.org`.

Useful entry points:

| URL | What it is |
| --- | --- |
| `/admin/` | Unfold admin (users, organisations, projects, roles & permissions) |
| `/docs/`, `/redoc/`, `/api/schema/` | OpenAPI 3 schema and UIs (`AGARI_PUBLIC_DOCS` in production) |
| `/info/health`, `/info/health/db`, `/info/version` | health probes used by the chart, and the release version |
| `/info/permissions`, `/info/whoami` | the permission → roles mapping and the caller's roles |
| `/protocol/openid-connect/token`, `/.well-known/openid-configuration` | Keycloak-compatible login (no realm segment) |

## API endpoints

All routes are served from the site root (no `/api` prefix).

| Group | Endpoints |
| --- | --- |
| Health & info | `GET /info/health`, `GET /info/health/db`, `GET /info/version`, `GET /info/whoami`, `POST /info/userid`, `GET /info/permissions`, `GET /info/permissions/meta`, `POST /info/permissions/check` |
| Login & tokens | `POST /users/sign-in-link` (emails a sign-in link; never returns it), `POST /users/refresh-token`, `PUT /users/email`. There are no passwords: every sign-in, the Django admin's included (`/admin/login/`), is by emailed one-time link |
| OIDC (Keycloak-compatible) | `GET /.well-known/openid-configuration`, `POST /protocol/openid-connect/token`, `POST /protocol/openid-connect/token/introspect`, `GET /protocol/openid-connect/userinfo`, `GET /protocol/openid-connect/certs`, `GET /magic-link` (system admins only) |
| Users | `GET/POST /users/`, `GET/PUT/POST/DELETE /users/<id>`, `DELETE /users/<id>/hard-delete`, `GET /users/<id>/roles` |
| Organisations | `GET/POST /organisations/`, `GET/PUT/DELETE /organisations/<id>`, `GET/POST /organisations/<id>/members`, `GET /organisations/<id>/members/<user_id>`, `DELETE /organisations/members`, `POST /organisations/<id>/owner` |
| Projects | `GET/POST /projects/`, `GET/PUT/DELETE /projects/<id>`, `POST /projects/<id>/restore`, `GET/POST /projects/<id>/users`, `DELETE /projects/<id>/users/<user_id>`, `GET /projects/<id>/members/<user_id>` |
| Pathogens & schemas | `GET/POST /pathogens/`, `GET/PUT/DELETE /pathogens/<id>`, `POST /pathogens/<id>/restore`, `GET/POST /schemas/`, `GET /schemas/<id>` |
| Submissions | `GET/POST /projects/<id>/submissions`, `GET/PUT/DELETE /projects/<id>/submissions/<sid>`, `GET /projects/<id>/submissions/<sid>/isolates[/<iid>]`, `POST .../files`, `DELETE .../files/<fid>`, `POST .../overwrite`, `GET/POST .../validate`, `POST .../publish`, `POST .../unpublish` |
| Search & download | `POST /search/`, `POST /search/reindex`, `POST /search/reindex/<sid>`, `POST /download/isolates`, `POST /download/query` |
| Invites | `GET/DELETE /invites/project/<pid>` and `.../<user_id>`, `GET/DELETE /invites/organisation/<oid>` and `.../<user_id>`, `POST /invites/project/<token>/accept`, `POST /invites/organisation/<token>/accept`, `POST /invites/email/<token>/confirm`, `POST /invites/login/<token>/accept` |
| Activity & jobs | `GET /activity-log/<resource_id>`, `GET /admin/stats`, `GET /admin/jobs`, `GET/POST/DELETE /admin/jobs/<job_id>` |
| API docs | `GET /docs/`, `GET /redoc/`, `GET /api/schema/` |
| Admin UI | `/admin/` (Unfold) |

The legacy `2` spellings (`submissions2`, `upload2`, `files2`, `validate2`,
`publish2`, `unpublish2`) still resolve to the same views for one release, so a
browser on the previous SPA build keeps working; they are due to be removed.

## Development

```console
uv run pytest                     # ~1100 tests: RBAC, URL contract, workflows, JWT, chart
uv run ruff check && uv run ruff format --check
uv run manage.py check            # includes the AGARI RBAC/URL checks
uv run manage.py check --deploy   # production settings
uv run manage.py agari_worker --queue-name submissions,search
```

`tests/integration` runs against a real Elasticsearch, MinIO and the queue
worker when they are there, and skips otherwise. CI provides them; locally:

```console
docker run -d --name es -p 9200:9200 -e discovery.type=single-node \
  -e xpack.security.enabled=false -e ES_JAVA_OPTS="-Xms512m -Xmx512m" \
  docker.elastic.co/elasticsearch/elasticsearch:7.17.15
docker run -d --name minio -p 9000:9000 -e MINIO_ROOT_USER=agari \
  -e MINIO_ROOT_PASSWORD=agari-secret bitnamilegacy/minio:2025.5.24-debian-12-r5
AGARI_TEST_ELASTICSEARCH_URL=http://localhost:9200 \
AGARI_TEST_S3_ENDPOINT=http://localhost:9000 \
AGARI_TEST_S3_ACCESS_KEY=agari AGARI_TEST_S3_SECRET_KEY=agari-secret \
uv run pytest tests/integration
```

Keep `ES_JAVA_OPTS`: without it Elasticsearch takes half the machine's RAM for
its heap (15 GiB on a 30 GiB laptop) and keeps it, which is enough to run a
desktop out of memory next to a k3d stack. CI sets the same 512 MiB.

Coverage is gated at 100% (line and branch) in CI, which runs the integration
tests on Postgres. Search and object storage are only exercised there, so a
local `uv run pytest --cov` without those services reports less and fails the
gate; run it with the variables above to match CI.

`tests/fixtures/agari-index-mapping.json` is a copy of the stack chart's index
mapping; update it when the chart's changes.

The test suite is the specification: `tests/test_rbac.py` and
`tests/test_permission_registry.py` pin the RBAC behaviour, and
`tests/test_settings_contract.py` pins the deployment environment contract.

## Releasing

The version lives in exactly one place: `[project].version` in `pyproject.toml`,
read at runtime by `config/version.py`. `GET /info/version`, `GET /info/health`,
`GET /` and the OpenAPI schema (`/docs/`, `/api/schema/`) all report it;
`tests/test_version_contract.py` pins it to valid semver.

To cut a release:

1. Bump `version` in `pyproject.toml` — semver: **patch** for fixes, **minor**
   for new endpoints or fields, **major** for breaking path/payload/status
   changes.
2. `uv run pytest` and `uv run ruff check`.
3. Commit, then tag: `git tag v0.3.0 && git push origin --tags`.

## Deployment

Image, Helm chart, environment variables, RS256 keys and backups are covered in
[docs/deployment.md](docs/deployment.md); the chart itself lives in
`agari-stack/charts/`.

### Images

CI builds every image; nothing is built by hand, and staging and production run
the same images.

- Platform: push to `master` and the [image workflow](https://github.com/OpenUpSA/agari-platform/actions/workflows/image.yml)
  publishes `ghcr.io/openupsa/agari-platform:<short hash>`.
- Frontend: push to agari-frontend `main` and its `image` workflow publishes
  `ghcr.io/openupsa/agari-frontend:v2-<short hash>`. The run summary prints the
  image digest and the deploy commands. The chart's `agari-frontend.env.agariEnv`
  (`staging` or `production`) decides which API the SPA calls.

Wait for the workflows to go green. Treat a published tag as fixed: re-running a
workflow for the same commit pushes a different image under the same tag, and
nodes that already hold the tag keep their copy. Pin the frontend by digest
(`v2-<hash>@sha256:<digest>`) as the run summary shows.

### Deploying to v2 staging

1. On the controller (`ssh ubuntu@k8s-controller.sanbi.ac.za`):

   ```sh
   cd ~/agari-stack && git pull -q && helm dependency update charts/agari-stack >/dev/null
   helm upgrade agari charts/agari-stack -n agari-staging-v2 --reuse-values \
     --set agari-platform.image.tag=<hash> \
     --set agari-frontend.image.tag=v2-<hash>@sha256:<digest> --wait --timeout 15m
   ```

   Leave out whichever `--set` has not changed. Migrations run before the new
   pods start.
2. Check: `curl -s https://api-v2-staging.openup.org.za/info/health` and
   `kubectl -n agari-staging-v2 get pods`.
3. Pin the new tags in `agari-stack/values/staging.yaml`, so later config
   upgrades don't roll the images back.

Roll back with `helm -n agari-staging-v2 rollback agari <REVISION> --wait`
(revisions: `helm -n agari-staging-v2 history agari`). Database migrations are
not undone by a rollback. Optional UAT fixtures:
`kubectl -n agari-staging-v2 exec deploy/agari-platform-web -c web -- python manage.py seed_uat_data --force`.

### Deploying to v2 production

Promote the tags that passed on staging; production never gets its own build.

1. Pin the tags in `agari-stack/values/production-v2.yaml`, commit and push.
2. On the controller:

   ```sh
   cd ~/agari-stack && git pull -q && helm dependency update charts/agari-stack >/dev/null
   helm upgrade agari charts/agari-stack -n production-v2 \
     --reuse-values -f values/production-v2.yaml --wait --timeout 15m
   ```

3. Check: `curl -s https://folio-ilifu.openup.org.za/info/health`,
   `kubectl -n production-v2 get pods`, and that https://agari.openup.org.za/
   loads.

`--reuse-values` keeps the credentials stored in the release, so a routine
upgrade needs no secrets file. The untracked `agari-production-v2-secrets.yaml`
is only needed to install the release from scratch or to change a credential:
add `-f <secrets file>` then. Never upgrade with `-f values/production-v2.yaml`
alone: without `--reuse-values` or the secrets file the credentials fall back
to the chart's public defaults.

Roll back with `helm -n production-v2 rollback agari <REVISION> --wait`
(revisions: `helm -n production-v2 history agari`). Migrations are not undone.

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
apps/jobs/             /admin/jobs + /admin/stats views
deploy/docker/         local full stack (compose)
deploy/helm/agari/     Kubernetes chart (see its own README)
tests/                 compatibility + RBAC test suite
```
