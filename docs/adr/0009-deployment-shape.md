# 9. One image, one chart, one compose file

* Status: accepted
* Date: 2025-01
* Scope: `Dockerfile`, `deploy/docker/compose.yaml`, `deploy/helm/agari/`

## Context

The legacy deployment was a chart per concern: `folio` for the API, `keycloak`
for identity, `keycloak-db` and `folio-db` for their databases, plus
`elasticsearch`, `minio`, `kafka`, `song`, `score`, `maestro` and `arranger`.
Each had its own image, its own values, its own ingress and its own idea of where
the others lived. Bringing the stack up meant getting a dozen charts to agree,
and a change to the identity provider's configuration was a change to a chart
that only one person understood.

## Decision

**One image.** The same build runs the web process (gunicorn), the worker
(`manage.py agari_worker`) and migrations (`manage.py migrate`). The role is the
command, not the artifact, so there is no way for the web and worker to run
different code — a class of bug the legacy split had by construction.

**One chart**, `deploy/helm/agari`, replacing `folio` and `keycloak` (and their
database charts, since the platform owns its own schema). The charts for
`song`, `score`, `maestro`, `arranger`, `kafka`, `elasticsearch` and `minio` are
untouched: they are other services, and this project is not a rewrite of them.

**One compose file**, `deploy/docker/compose.yaml`, for local work: `postgres`,
`minio`, `minio-init`, `elasticsearch`, `migrate`, `web`, `worker`. It uses the
same environment variable names as the chart, so a setting that works locally
works in the cluster.

The chart keeps the decisions that are genuinely deployment-specific in values,
not in templates: `existingSecret` (bring your own Secret, or let the chart
render one), `postgresql.enabled` (bundled or managed), `config.database.host`
(required when the bundled database is off), `migrations.syncRoles`,
`autoscaling`, `ingress.extraHosts`, `config.behaviour.*` and the JWT algorithm.

## Consequences

* Fewer moving parts, which was the point: two charts and two images disappear,
  and with them the Keycloak realm import, the client-secret plumbing and the
  identity-provider database.
* The chart is the only place that knows the environment variable names, and
  `tests/test_settings_contract.py` reads the templates as text to assert that
  every variable the chart sets is one the settings module reads. A rename on
  either side fails the suite.
* Helm renders large integers in scientific notation, so every numeric value is
  emitted as `{{ … | int64 | quote }}`. This is not cosmetic: a port or a
  lifetime rendered as `6e+01` is a broken deployment.
* `.helmignore` must not contain `!` negations. Helm ignores them, and negating
  the ignore file itself breaks the chart; the troubleshooting table in
  [deployment.md](../deployment.md) says so because it is easy to reintroduce.
* The migrate Job is a `pre-install`/`pre-upgrade` hook with `backoffLimit: 3`,
  so a failed migration blocks the release instead of rolling out pods that
  cannot serve.
* Local compose is not a production topology: it runs one replica of everything,
  with no TLS and no resource limits. It exists to run the test suite and the
  app, not to be a staging environment.

## Alternatives considered

* **Separate web and worker images.** Rejected: two builds of the same code, and
  a version skew that only shows up under load.
* **Keep the `folio` chart and add a Django one.** Rejected: two charts for one
  service, and the old one would keep its Keycloak assumptions.
* **A `docker-compose`-only story.** Rejected: the existing deployment is
  Kubernetes, and the chart is how the other services are deployed.
* **An operator/CRD.** Rejected as premature: one service, one chart, and the
  chart is readable by anyone who knows Helm.