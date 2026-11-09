# AGARI platform chart

Deploys the Django application that replaced `agari-folio` (Flask) and Keycloak:

| Workload | Purpose |
| --- | --- |
| `Deployment/<fullname>` | gunicorn web/API process |
| `Deployment/<fullname>-worker` | `manage.py agari_worker` — sequence splitting, reindexing, email |
| `Job/<fullname>-migrate` | `migrate` + `sync_roles` (+ the first administrator when `bootstrap.adminEmail` is set), run as a `pre-install`/`pre-upgrade` hook |
| `Service/<fullname>` | ClusterIP service for the web process |
| `Ingress` | routes the API and the docs (optional) |
| `ConfigMap/<fullname>` | every non-secret environment variable |
| `Secret/<fullname>` | credentials; skipped when `existingSecret` is set |
| `StatefulSet/<fullname>-postgresql` | bundled PostgreSQL (optional) |
| `HorizontalPodAutoscaler` | optional, `autoscaling.enabled` |

PostgreSQL, Elasticsearch and S3/MinIO are the only stateful dependencies. The
bundled PostgreSQL is convenient for a single-node install; a managed database
is the better default everywhere else — pass `postgresql.enabled=false`.
Whatever you point at has to be **PostgreSQL 15 or newer**: Django 6.1 refuses
to connect to anything older, and the legacy `folio-db` ran 14.

## Prerequisites

* Kubernetes 1.25+ and an ingress controller if `ingress.enabled`.
* A container image built from the repository `Dockerfile` (see the root
  `README.md`), reachable as `image.repository:image.tag`.
* An S3-compatible bucket (MinIO or AWS S3) and an Elasticsearch 7.17/8.x
  endpoint. Neither is bundled: the legacy `minio`/`elasticsearch` charts, a
  managed service, or `deploy/docker/compose.yaml` for a local stack all work.
* `secret.objectStorageAccessKey` / `secret.objectStorageSecretKey` (or an
  `existingSecret` that provides them) — the application refuses to start
  without object storage credentials, and the chart fails the render instead of
  shipping a pod that crash-loops.

## Install

```console
helm install agari deploy/helm/agari \
  --namespace agari --create-namespace \
  --set secret.objectStorageAccessKey=minioadmin \
  --set secret.objectStorageSecretKey=minioadmin \
  --set config.objectStorage.endpoint=http://minio.minio.svc.cluster.local:9000 \
  --set config.objectStorage.publicEndpoint=https://files.example.org \
  --set config.elasticsearch.url=http://elasticsearch.master.svc.cluster.local:9200
```

`djangoSecretKey` and the bundled `databasePassword` are generated on first
install and reused on upgrades (via `helm lookup`), so tokens survive an
upgrade even though the Secret is re-rendered.

Upgrade and uninstall:

```console
helm upgrade agari deploy/helm/agari -f my-values.yaml
helm uninstall agari
```

`helm uninstall` leaves the bundled PostgreSQL PVC (and your object storage)
untouched.

## Access

The API is served at `http://<ingress.host>/`. Health, discovery and the
Frontend-compatible routes:

| Path | Notes |
| --- | --- |
| `/info/health`, `/info/health/db` | liveness / readiness |
| `/protocol/openid-connect/token` | Keycloak-compatible login |
| `/.well-known/openid-configuration` | OIDC discovery (`issuer` = `SITE_URL`) |
| `/api/schema/`, `/docs/`, `/redoc/` | OpenAPI document and UIs, only when `config.behaviour.publicDocs` |

`DJANGO_ALLOWED_HOSTS` is derived from `ingress.host` + `ingress.extraHosts`
plus the in-cluster DNS names, so keep the ingress host list in the chart rather
than patching the ConfigMap by hand.

## Values

Only the interesting ones — `values.yaml` has the rest, with comments.

| Value | Default | Description |
| --- | --- | --- |
| `image.repository` / `image.tag` | `ghcr.io/agari/agari-platform` / appVersion | Application image. |
| `web.replicaCount` | `1` | API replicas. |
| `web.workers` / `web.concurrency` | `3` / `4` | gunicorn workers and threads. |
| `web.livenessProbe` / `web.readinessProbe` | `/info/health` | Probe timings (the `Host` header is sent explicitly). |
| `worker.replicaCount` | `1` | Worker replicas; one worker drains all queues by default. |
| `worker.queues` | `""` | Comma separated queue names; empty = every queue in `TASKS` (`default,submissions,search`). |
| `worker.pollIntervalSeconds` | `""` | Worker poll interval; empty uses the command default. |
| `migrations.enabled` | `true` | Run the `migrate`/`sync_roles` hook Job. |
| `migrations.syncRoles` | `true` | Also run `manage.py sync_roles` (idempotent). |
| `bootstrap.adminEmail` | `""` | First administrator: create/promote this account in the hook Job. Empty skips the step. |
| `bootstrap.adminName` / `adminSurname` | `""` | Profile fields for `bootstrap.adminEmail`. |
| `bootstrap.setPassword` | `false` | Force the `secret.adminPassword` value through when it comes from `existingSecret` (Helm cannot read it). Unset values in `secret.adminPassword` are used automatically. |
| `bootstrap.resetPassword` | `false` | Also replace the password of an existing account. |
| `bootstrap.superuser` | `false` | Make the account a Django superuser rather than just `system-admin`. |
| `service.type` / `service.port` | `ClusterIP` / `80` | Service exposure. |
| `ingress.enabled` | `true` | Create the Ingress. |
| `ingress.className` | `nginx` | Ingress class. |
| `ingress.host` | `agari.local` | Primary host; also drives `SITE_URL`, CSRF and ALLOWED_HOSTS. |
| `ingress.tls` | `[]` | Standard Ingress TLS blocks. |
| `ingress.extraHosts` | `[]` | Additional hosts/paths (e.g. the legacy `folio.local`) routed to the same service. |
| `autoscaling.enabled` | `false` | HPA on CPU; do not combine with a non-empty `web.replicaCount` expectation. |
| `config.djangoDebug` | `false` | `DJANGO_DEBUG`. |
| `config.logLevel` | `INFO` | Root log level. |
| `config.secureSslRedirect` | `false` | Set to `true` once TLS terminates at the ingress (production default of the app). |
| `config.hstsSeconds` | `31536000` | `SECURE_HSTS_SECONDS`. |
| `config.siteUrl` / `config.frontendUrl` | derived / `""` | Public URLs used in invite emails and CORS checks. |
| `config.corsAllowedOrigins` | `[]` | Extra allowed browser origins. |
| `config.keycloak.*` | see `values.yaml` | Client ids and `clientSecrets` for confidential clients. |
| `config.jwt.signingAlgorithm` | `HS256` | `HS256` or `RS256`/`RS384`/`RS512`. |
| `config.jwt.accessTokenLifetimeMinutes` / `refreshTokenLifetimeDays` | `60` / `7` | Token lifetimes. |
| `config.jwt.privateKeyPath` | `/etc/agari/jwt/private.pem` | Where the RS256 key is mounted (set automatically when the algorithm is RS\*). |
| `config.database.*` | `agari` / `agari` / `""` / `5432` | Name, user, host and port. Host defaults to the bundled service. |
| `config.objectStorage.*` | `http://minio:9000` etc. | S3/MinIO endpoint, public (signed URL) endpoint, bucket, region, TLS. |
| `config.elasticsearch.*` | `http://elasticsearch:9200`, index `agari` | Search cluster; `username` enables Basic auth. |
| `config.email.*` | console backend | `defaultFrom`, and `host`/`port`/`username`/`useTls`/`useSsl` for any SMTP relay (with `email.backend` set to the SMTP backend). `sendgridApiKey` switches to SendGrid's relay and wins over `host`. |
| `config.behaviour.allowDuplicateIsolateIds` | `true` | Legacy duplicate handling on upload. |
| `config.behaviour.requireFastaFile` | `false` | Reject submissions without a FASTA file. |
| `config.behaviour.publicDocs` | `false` | Serve `/api/schema`, `/docs`, `/redoc` without a token. |
| `config.behaviour.exposeAdminApi` | `true` | Legacy `/admin/stats` and `/admin/jobs` (system-admin only). |
| `config.behaviour.allowUserIdHeader` | `false` | Legacy `X-User-Id` impersonation. Never enable on a shared network. |
| `secret.djangoSecretKey` | generated | `DJANGO_SECRET_KEY`; also signs HS256 tokens. |
| `secret.databasePassword` | generated | DB password for app and bundled PostgreSQL. |
| `secret.objectStorageAccessKey` / `SecretKey` | required | S3/MinIO credentials. |
| `secret.elasticsearchPassword` | `""` | Only used with `config.elasticsearch.username`. |
| `secret.keycloakClientSecret` | `""` | Secret of the confidential `dms` client. |
| `secret.sendgridApiKey` | `""` | Switches the mailer to SendGrid. |
| `secret.adminPassword` | `""` | Password for `bootstrap.adminEmail`. Used whenever set; empty means the administrator starts passwordless (invite/magic-link flow). |
| `secret.jwtPrivateKey` | `""` | PEM private key; required when `config.jwt.signingAlgorithm` is `RS*`, ignored for `HS256` (prefer `existingSecret`). |
| `existingSecret` | `""` | Use a pre-existing Secret instead of the chart-managed one. |
| `extraEnv` / `extraEnvFrom` | `[]` | Extra environment for every container. |
| `postgresql.*` | enabled | Bundled PostgreSQL: image, auth, persistence, resources. |

## Bringing your own Secret

Set `existingSecret: my-secret` and the chart stops creating one; every
environment variable then reads from it. Required keys:

| Key | Needed for |
| --- | --- |
| `djangoSecretKey` | Django `SECRET_KEY`, JWT signing when `HS256` |
| `databasePassword` | database login |
| `objectStorageAccessKey`, `objectStorageSecretKey` | S3/MinIO auth |

Optional keys (their env vars are `optional: true`, so omitting them is safe):
`elasticsearchPassword`, `keycloakClientSecret`, `sendgridApiKey`, `emailPassword`
(SMTP password) and `adminPassword` (the `bootstrap.adminEmail` password).

`jwt-private-key.pem` is different: with `config.jwt.signingAlgorithm` set to
`RS*` it is **required** (the pods will not start without it), and with `HS256` it
is ignored. Because that key is mounted as a file rather than read through an
`optional: true` env var, the chart cannot fall back — an `existingSecret` in
RS256 mode must contain it.

## RS256 (rotatable signing keys)

```console
helm upgrade agari deploy/helm/agari \
  --set config.jwt.signingAlgorithm=RS256 \
  --set-file secret.jwtPrivateKey=./signing-key.pem
```

The private key is mounted read-only at `config.jwt.privateKeyPath` and the
public half is derived from it, so `VERIFYING_KEY` and the `kid` published at
`/protocol/openid-connect/certs` can never drift. With `HS256`
the JWKS document is empty (`{"keys": []}`) — the single intentional difference
from Keycloak.

## External database

```console
helm upgrade agari deploy/helm/agari \
  --set postgresql.enabled=false \
  --set config.database.host=agari.cluster-abc.eu-west-1.rds.amazonaws.com \
  --set config.database.user=agari --set config.database.name=agari \
  --set secret.databasePassword=...
```

`DB_CONN_MAX_AGE` (default 60s) keeps persistent connections; keep it below the
database's idle timeout.

## Notes and caveats

* The worker and the web process share the same image, ConfigMap and Secret;
  `worker.queues` is the only difference besides the command.
* Scaling the worker horizontally is safe: `django-tasks-db` claims tasks with
  `SELECT ... FOR UPDATE SKIP LOCKED`.
* `deploy/docker/compose.yaml` mirrors this chart (same environment variables)
  for local development, so behaviour differences between local and cluster
  installs are configuration only.
* To sanity-check a render on the command line:

  ```console
  helm template agari deploy/helm/agari --set secret.objectStorageAccessKey=a --set secret.objectStorageSecretKey=b
  ```

  and to validate the environment contract against the application's settings:

  ```console
  helm template agari deploy/helm/agari ... --show-only templates/configmap.yaml
  # then source those variables and run: python manage.py check --deploy
  ```
