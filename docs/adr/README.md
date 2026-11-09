# Architecture decision records

Short records of the choices that shape `agari-platform`: what was decided, what
else was on the table, and what the decision costs. They describe the system as
built, not as planned — if the code and an ADR disagree, the code wins and the
ADR needs an update.

Format: context → decision → consequences → alternatives considered. One file per
decision, numbered, append-only; supersede rather than rewrite.

| # | Decision | Status |
|---|----------|--------|
| [0001](0001-django-as-the-platform.md) | Replace Flask *and* Keycloak with one Django project | Accepted |
| [0002](0002-rbac-on-groups-and-memberships.md) | RBAC on Django groups, membership rows and a permission registry | Accepted |
| [0003](0003-background-tasks-on-django-tasks-db.md) | Background work on `django-tasks-db` with one worker for every queue | Accepted |
| [0004](0004-object-storage-on-s3.md) | Object storage through `django-storages`/S3 (MinIO in-cluster) | Accepted |
| [0005](0005-keycloak-compatible-oidc.md) | Keep a Keycloak-compatible OIDC surface, and verify JWTs | Accepted |
| [0006](0006-admin-ui-and-api-documentation.md) | Unfold for the admin, DRF and drf-spectacular for the API | Accepted |
| [0007](0007-email-through-django-mailers.md) | Email through Django `MAILERS` (SMTP), not SendGrid's HTTP API | Accepted |
| [0008](0008-one-error-envelope.md) | One JSON error envelope for the entire API | Accepted |
| [0009](0009-deployment-shape.md) | Ship a Helm chart alongside the existing charts, plus compose for local work | Accepted |

Related reading: [../architecture.md](../architecture.md) (component map),
[../rbac.md](../rbac.md) (permission table),
[../api-compatibility.md](../api-compatibility.md) (endpoint contract),
[../deviations.md](../deviations.md) (every intentional difference).
