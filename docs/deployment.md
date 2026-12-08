# Deployment

One image runs every role — web, worker and migrations — and every setting is an
environment variable with a working default, so a container starts with nothing
but the secrets. There is no Keycloak to seed and no Flask process to supervise:
the stack is Postgres + object storage + this image (+ Elasticsearch if you want
search).

```
                 ┌─────────────────────────────────────────┐
  browser ──TLS──┤ ingress / load balancer                  │
   (React SPA)   └───────────────┬─────────────────────────┘
                                 │  /info/*, /users/*, /projects/*, /protocol/openid-connect/*
                     ┌───────────▼────────────┐
                     │ web   (gunicorn gthread)│  static files via WhiteNoise
                     └───┬────────┬────────┬───┘
                         │        │        │
              ┌──────────▼──┐ ┌───▼────┐ ┌─▼─────────────┐
              │ PostgreSQL  │ │ S3/MinIO│ │ Elasticsearch │
              └──────┬──────┘ └─────────┘ └───────────────┘
                     │
              ┌──────▼────────────────┐
              │ worker (django-tasks-db)│  submissions, search, default queues
              └───────────────────────┘
```

## The image

[`Dockerfile`](../Dockerfile) is a two-stage build:

* **builder** — `uv export --frozen --no-dev` produces a hash-checked
  requirements file which is pip-installed into `/opt/venv` (the lock file is the
  only source of versions).
* **runtime** — `python:3.13-slim` + `libpq5` + `curl`, a `agari` user (uid
  10001), the venv, the source, and **static files already collected** so the
  container never needs write access. `config.settings.prod` is the default
  `DJANGO_SETTINGS_MODULE`.

```console
docker build -t agari-platform:2.0.0 .
docker run --rm -e DJANGO_SECRET_KEY=… -e OBJECT_STORAGE_ACCESS_KEY=… \
  -e OBJECT_STORAGE_SECRET_KEY=… agari-platform:2.0.0 python manage.py check --deploy
```

| Setting | Value | Why |
| --- | --- | --- |
| `CMD` | `gunicorn config.wsgi --worker-class gthread --workers 3 --threads 4 --timeout 120` | The workload is I/O bound (Postgres, S3, Elasticsearch); 12 concurrent requests per pod |
| `HEALTHCHECK` | `GET /info/health` | Cheap, no database round-trip; `/info/health/db` is the deep check |
| `USER` | `agari` (10001) | Non-root, no shell |
| `PORT` | `8000` | Used by the healthcheck only |

`python manage.py check` runs at build time, so a broken settings schema or an
API view without an access declaration fails the build (checks `core.E001`–`E005`).

## Local stack (Docker Compose)

[`deploy/docker/compose.yaml`](../deploy/docker/compose.yaml) brings up the whole
platform — Postgres, MinIO (+ bucket bootstrap), Elasticsearch, a one-shot
migrate job, web and worker — with the same variable names as the chart.

```console
cd deploy/docker
AGARI_ADMIN_EMAIL=me@example.org docker compose up --build
docker compose logs -f worker
docker compose down -v                    # also drops the volumes
```

The one-shot `migrate` service runs `migrate` and then `bootstrap_admin`, so the
administrator named by `AGARI_ADMIN_EMAIL` exists as soon as the stack is up
(leave the variable unset and nothing is created). `sync_roles` needs no manual
run either: `migrate` fires it through `post_migrate`. To promote somebody later:

```console
docker compose run --rm web python manage.py bootstrap_admin --email me@example.org
```

The Compose `worker` command is `python -u manage.py agari_worker` with no
`--queues` flag: the command reads `settings.TASKS` and therefore can never drift
from the queues the API enqueues into. Elasticsearch is optional — without it
`POST /search/` answers `503` and everything else works.

## Kubernetes (Helm)

The chart lives in [`deploy/helm/agari`](../deploy/helm/agari) and has its own
[README](../deploy/helm/agari/README.md) with the full values reference. The
short version:

```console
helm upgrade --install agari deploy/helm/agari \
  --namespace agari --create-namespace \
  --set ingress.host=agari.example.org \
  --set config.siteUrl=https://agari.example.org \
  --set existingSecret=agari-config       # recommended for real deployments
```

Workloads it creates:

| Object | Purpose |
| --- | --- |
| `Deployment/…` | web (gunicorn) — replicas, `web.resources`, `/info/health` probes, optional HPA |
| `Deployment/…-worker` | `manage.py agari_worker --queues …`; scales independently of web |
| `Job/…-migrate` | `pre-install`/`pre-upgrade` hook: `migrate --noinput`, then `sync_roles` (idempotent) |
| `Service`, `Ingress` | ClusterIP + optional ingress with `proxy-body-size: 1000m` (submission uploads) |
| `ConfigMap` | every non-secret setting, including the rendered hosts/URLs |
| `Secret` | only when `existingSecret` is empty (see below) |
| `ServiceAccount`, `HPA` (optional), bundled `StatefulSet`+`PVC` for Postgres (optional) |

### Secrets

Two ways, never both:

* `existingSecret: <name>` — you manage the Secret; the chart renders none.
* otherwise the chart renders one from `secret.*` in `values.yaml`.

| Key | Required | Used for |
| --- | --- | --- |
| `djangoSecretKey` | yes | `DJANGO_SECRET_KEY` (also derives HS256 JWT keys) |
| `databasePassword` | yes | `DB_PASSWORD` |
| `objectStorageAccessKey`, `objectStorageSecretKey` | yes | S3/MinIO credentials |
| `elasticsearchPassword` | when `config.elasticsearch.username` is set | basic auth |
| `emailPassword` | when `config.email.username` is set | SMTP relay |
| `sendgridApiKey` | optional | switches the mailer to SendGrid |
| `jwtPrivateKey` | required when `config.jwt.signingAlgorithm` is `RS*` | mounted at `config.jwt.privateKeyPath` |

[`tests/test_settings_contract.py`](../tests/test_settings_contract.py) reads the
chart templates and the settings schema and fails if an env name, a `secretKeyRef`
key or the "optional vs required" contract drifts.

### JWT signing

* **HS256** (default) — keys are derived from `DJANGO_SECRET_KEY` with the legacy
  `"agari-jwt-<purpose>"` labels. Tokens carry no `kid` and the JWKS document is
  an empty key set: the one intentional difference from Keycloak. Nothing else
  changes, and no secret has to be rotated in two places.
* **RS256/RS384/RS512** — set `config.jwt.signingAlgorithm` and provide a private
  key (`secret.jwtPrivateKey` or your `existingSecret`), then point
  `config.jwt.privateKeyPath` at the mounted file. The chart refuses to render
  when the algorithm is `RS*` and no key is supplied, because the key is mounted
  as a file (not an `optional: true` env var) and a missing one leaves the pods
  in `CreateContainerConfigError`. The public key is derived from
  the private one, so the JWKS endpoint can never publish a stale half. Rotating
  the key pair changes `kid` and clients re-fetch `/protocol/openid-connect/certs`.

Generate a pair with:

```console
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out jwt-private-key.pem
```

### Bundled or external Postgres

**PostgreSQL 15 or newer is required.** Django 6.1 checks the server version on
connect and raises `NotSupportedError: PostgreSQL 15 or later is required
(found …)` against anything older — the legacy `folio-db` chart ran `postgres:14`,
so an existing database has to be dumped and restored into a supported server
(see [Importing an existing `folio-db`](#importing-an-existing-folio-db)). The
bundled image is `postgres:17-alpine`; a managed instance only has to be 15+.

`postgresql.enabled=true` (default) deploys a single-instance StatefulSet with an
8 Gi `PVC` — enough for evaluation and small deployments. For anything real set
`postgresql.enabled=false` and `config.database.host` to a managed instance; the
chart then requires no database credentials beyond `databasePassword`. Remember
`config.database.connMaxAge` (default 60 s) when a pooler sits in front of the
database, and set `database.name`/`user` to match.

### Migrations and roles

The hook Job runs before the new pods roll, so migrations are never applied by a
serving pod. `migrations.syncRoles=true` additionally re-runs `sync_roles`, which
mirrors the permission registry into `auth.Group`/`auth.Permission` rows — that
is what keeps the admin UI and `user.has_perm()` in step with
[`apps/core/permissions.py`](../apps/core/permissions.py) after a release that
adds a permission.

```console
helm get manifest agari | grep -A3 "kind: Job"     # inspect the rendered hook
kubectl --namespace agari logs job/agari-migrate
kubectl --namespace agari exec deploy/agari -- python manage.py migrate --check
```

## Configuration

Every knob is an environment variable; [`.env.example`](../.env.example) is the
annotated master list and the chart README has the values mapping. The groups:

| Group | Variables | Notes |
| --- | --- | --- |
| Core | `DJANGO_SECRET_KEY`, `DJANGO_DEBUG`, `DJANGO_ALLOWED_HOSTS`, `DJANGO_TIME_ZONE`, `SITE_URL`, `FRONTEND_URL`, `ENVIRONMENT` | `SITE_URL` is used to build invite links |
| Security | `DJANGO_CSRF_TRUSTED_ORIGINS`, `CORS_ALLOWED_ORIGINS`, `DJANGO_SECURE_SSL_REDIRECT`, `DJANGO_SECURE_HSTS_SECONDS` | prod settings only; keep TLS termination in mind |
| Database | `DATABASE_URL` **or** `DB_NAME`/`DB_USER`/`DB_PASSWORD`/`DB_HOST`/`DB_PORT`, `DB_CONN_MAX_AGE` | `DATABASE_URL` wins |
| Object storage | `OBJECT_STORAGE_ENDPOINT`, `OBJECT_STORAGE_PUBLIC_ENDPOINT`, `OBJECT_STORAGE_BUCKET`, `OBJECT_STORAGE_REGION`, `OBJECT_STORAGE_ACCESS_KEY`, `OBJECT_STORAGE_SECRET_KEY`, `OBJECT_STORAGE_USE_SSL` | the bucket must exist (Compose bootstraps it, the chart does not) |
| Search | `ELASTICSEARCH_URL`, `ELASTICSEARCH_INDEX`, `ELASTICSEARCH_USERNAME`, `ELASTICSEARCH_PASSWORD`, `ELASTICSEARCH_REQUEST_TIMEOUT` | unset URL ⇒ `/search/` returns `503` |
| Auth | `JWT_SIGNING_ALGORITHM`, `JWT_ACCESS_TOKEN_LIFETIME_MINUTES`, `JWT_REFRESH_TOKEN_LIFETIME_DAYS`, `JWT_PRIVATE_KEY_PATH`, `AGARI_ALLOW_USER_ID_HEADER`, `AGARI_SIGN_IN_LINK_RATE`, `AGARI_SIGN_IN_LINK_IP_RATE`, `AGARI_NUM_PROXIES` | sign-in link requests are limited per address and per client IP; set `AGARI_NUM_PROXIES` to the number of proxies in front of the app so the client IP is read correctly. Throttle counters live in the process cache |
| Email | `DEFAULT_FROM_EMAIL`, `EMAIL_BACKEND`, `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `EMAIL_USE_TLS`, `EMAIL_USE_SSL`, `SENDGRID_API_KEY` | SendGrid wins over `EMAIL_HOST`; with nothing set the console backend only logs invites |
| Behaviour | `ALLOW_DUPLICATE_ISOLATE_IDS`, `REQUIRE_FASTA_FILE`, `AGARI_PUBLIC_DOCS`, `AGARI_EXPOSE_ADMIN_API` | see [deviations.md](deviations.md) |
| Ops | `DJANGO_LOG_LEVEL`, `DJANGO_ADMIN_EMAIL` | JSON-ish single-line logs, each line carries `X-Request-ID` |

`DJANGO_ALLOWED_HOSTS`, `DJANGO_CSRF_TRUSTED_ORIGINS` and `CORS_ALLOWED_ORIGINS`
are lists. Both spellings work: a JSON array (what the chart renders) or a
comma-separated string (what a `.env` file wants). `django-environ`'s own list
cast only understands the second, which is why the settings module parses them
itself — a JSON array read as a comma-separated string yields hosts with literal
quotes in them, and every request is then rejected.

## Operations

```console
# create or promote the first administrator (there is no realm to import).
# There are no passwords: the administrator then signs in at /admin/login/
# (or in the SPA) with a link emailed to this address.
kubectl exec -it deploy/agari -- python manage.py bootstrap_admin \
  --email me@example.org --name Ada --surname Lovelace

# break-glass, when mail is down: print a one-time admin sign-in link
# (--app for a link to the SPA; any active account)
kubectl exec -it deploy/agari -- python manage.py sign_in_link me@example.org

# re-run the idempotent RBAC sync after editing the permission registry
kubectl exec deploy/agari -- python manage.py sync_roles

# rebuild the search index (enqueues one task per submission on the search queue)
curl -X POST -H "Authorization: Bearer $ADMIN" https://agari.example.org/search/reindex
```

`bootstrap_admin` is idempotent: run it again and it promotes the existing
account. `--password-env` and `--reset-password` are still accepted so older
charts keep deploying, but they only print a warning: no account has a
password, and the Django admin login at `/admin/login/` emails a one-time link
to active staff accounts instead. If mail is down, `sign_in_link` prints that
link to the terminal; it needs shell access to a pod, and every use is logged.
It sets
`is_staff` — the Unfold admin at `/admin/` requires it — and adds the
`system-admin` group, which is what `User.is_system_admin` and
`core.system_admin_access` are built on and which also carries the per-model
permissions the admin itself checks (see [rbac.md](rbac.md)). A bootstrapped
account can therefore run the whole admin without being a superuser;
`--superuser` is only needed for the model admins of third-party apps the
platform does not operate. `manage.py createsuperuser` also works, but any
password it asks for is discarded, and it bypasses the RBAC groups: the result
is a superuser without a role.

| Task | How |
| --- | --- |
| Logs | stdout/stderr, one line per event, each line carrying `[request_id=…]`; the same id is echoed on the response as `X-Request-ID` |
| Backups | `pg_dump` for Postgres **and** versioning/replication for the object-store bucket. Elasticsearch is derived data: rebuild it with `manage.py reconcile_search` |
| Restore | restore Postgres + bucket, then `manage.py reconcile_search`. Nothing else is stateful |
| Scaling web | raise `web.replicaCount` (or enable `autoscaling`); sessions live in Postgres, JWT is stateless |
| Scaling worker | raise `worker.replicaCount`; `django-tasks-db` claims tasks atomically, so replicas do not double-process |
| Draining | `terminationGracePeriodSeconds` ≥ gunicorn `--graceful-timeout` (30 s) so in-flight uploads finish |
| Upgrades | `helm upgrade` runs the migrate+sync_roles hook, then rolls the Deployments. Keep `migrations.backoffLimit` at 3: a failed migration blocks the release |
| Admin JS/CSS wrong after a deploy | `python manage.py collectstatic --noinput` happens in the image; clear the CDN/ingress cache for `/static/` |
| Submission stuck in "validating" | `manage.py recover_submissions` (the stack chart's maintenance CronJob runs it every 15 minutes): fails task rows whose worker died and re-queues the sequence check. Re-running a check only redoes isolates whose sequence is not stored yet |
| Long sequence checks | `AGARI_SEQUENCE_TASK_BUDGET` (default 3600 s) caps one task; isolates not reached by then get a timeout error. Each FASTA file is downloaded to the worker's `/tmp` once and read once, so give the worker pod ephemeral storage for the largest upload |
| Task table growth | `manage.py prune_db_task_results --queue-name '*' --min-age-days 30` (also in the maintenance CronJob) |
| Search index drift | Every write syncs the submission or project it touched (submissions at commit time, projects on the `search` queue), retrying with backoff while Elasticsearch is down. `manage.py reconcile_search [--dry-run]` compares the whole index with the database, indexes missing and stale documents and deletes orphaned ones; the stack chart runs it nightly (`searchReconcile`). A "Search index drift" line in its log means a sync was missed. Access never depends on the index: the search filter reads publish state, privacy and membership from the database on every query |
| Orphaned bucket objects | `manage.py storage_orphans` lists objects older than a day that no row refers to. It deletes nothing |

### Importing an existing `folio-db`

No import script ships with this repository: the mapping decisions are
deployment-specific, and a half-tested script is worse than a documented
procedure. What has to happen, in order:

1. **Dump and restore, do not point at the old server.** The legacy
   `folio-db` chart runs `postgres:14`, and Django 6.1 refuses to connect to
   anything older than PostgreSQL 15, so the data has to move. Restore a
   `pg_dump` from the old 14 instance into a 15+ server (the bundled image is
   `postgres:17-alpine`), then apply migrations and trim the schema of tables
   the new code does not own.
2. **Users first.** They live in Keycloak, not Postgres. Export them (realm
   export, or the admin API) and create Django users with the *same* `id` —
   `projects.user_id` and `submissions_log.user_id` hold Keycloak ids, so
   keeping them means the foreign keys line up with no mapping table.
   `preferred_username`/`email`/`given_name`/`family_name` map to
   `username`/`email`/`first_name`/`last_name`; the legacy `name`, `surname`,
   `title` and `bio` attributes map to the profile fields.
3. **Organisations.** `organisations.id` is already a UUID — import as-is.
   `projects.organisation_id` is a Keycloak *string* (`'default-org'` by
   default) and must be resolved to the UUID of the matching organisation row
   before load ([deviations.md](deviations.md) §4). Projects whose string
   matched no organisation were invisible in legacy; decide whether to drop them
   or attach them to a default organisation.
4. **Pathogens, projects, studies, submissions, logs** import column for
   column. `deleted_at` is preserved, so soft-deleted rows stay soft-deleted.
5. **Isolates.** The legacy `isolates` table is not in `init.sql`, so the live
   database is the source of truth for its columns. `isolate_data` is JSON and
   maps to the JSON field; `object_id` is the object-store key.
6. **Memberships.** Legacy kept project and organisation roles as Keycloak
   attributes (`project-admin`, `invite_role_<project_id>`, …). They become
   `ProjectMembership` / `OrganisationMembership` rows ([ADR 0002](adr/0002-rbac-on-groups-and-memberships.md)).
   A role that is not migrated is a permission that silently disappears, so
   verify this step per role rather than in aggregate.
7. **Administrators lose their roles.** Keycloak's `realm-admin`/`admin` roles
   have no Django equivalent on the user row, so a migrated administrator lands
   with no group membership and no access to `/admin/`. Promote each one with
   `python manage.py bootstrap_admin --email <address>`, which is idempotent and
   adds `is_staff` + the `system-admin` group.
8. **Elasticsearch is derived.** Rebuild it with `manage.py reconcile_search`
   after the load instead of migrating the index.
9. **Object storage is untouched.** Keep the bucket and the keys; `object_id`
   values are those keys.

Then: `manage.py sync_roles`, log in as a migrated user, and compare
`/info/whoami` against what the same user saw in legacy.

### Troubleshooting

| Symptom | Cause | Fix |
| --- | --- | --- |
| `401 {"error": "No authorization header"}` on a route that used to work anonymously | the route is not `public` and the SPA sent no token | check the Django guard column in [api-compatibility.md](api-compatibility.md) |
| `503` on `/search/*` | `ELASTICSEARCH_URL` unset, wrong, or the cluster is down | `curl $ELASTICSEARCH_URL/_cluster/health`; `/info/health` stays green by design |
| Uploads fail with `S3`/`403` errors | bucket missing, or credentials lack `s3:PutObject` | create the bucket (`mc mb …`), check `OBJECT_STORAGE_*` |
| `OperationalError: too many clients` | `DB_CONN_MAX_AGE` × (workers × threads + worker replicas) exceeds the server limit | lower `DB_CONN_MAX_AGE`, add a pooler, or scale down |
| Invite emails never arrive | console mailer (no `EMAIL_HOST`, no `SENDGRID_API_KEY`) | configure a relay; `helm` NOTES.txt warns about this, and `manage.py check` stays green by design |
| `manage.py check` fails with `core.E004` | a new API view has no access declaration | add one of the three declarations (`agari_permission`/`agari_permissions`, `authentication_required`, `public`) — see [rbac.md](rbac.md) |
| Chart render/`helm lint` fails after editing `.helmignore` | Helm ignores `!` negations, and negating the ignore file breaks the chart | keep the ignore file free of `!` lines |
