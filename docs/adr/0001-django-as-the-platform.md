# 0001 — Replace Flask *and* Keycloak with one Django project

* Status: accepted
* Date: 2026-10-03
* Supersedes: the `folio` and `keycloak` Helm charts

## Context

The platform was two services that each did half a job:

* `agari-folio` — a single ~3,750-line Flask module (`app.py`) plus `auth.py`,
  `permissions.py`, `worker.py`, `jobs.py`, `helpers.py`, `database.py`. Raw
  SQL through `psycopg2`, hand-written serialisation into dictionaries, no
  migrations, no ORM, no admin.
* Keycloak — identity, roles, groups, invite bookkeeping (invites were stored as
  *user attributes*), and the outbound email path (SendGrid credentials lived in
  its SMTP configuration).

Every feature that needed users touched both: an invitation was a Keycloak
attribute write plus an email template; a project membership was a Keycloak
attribute plus a row in Postgres; "who is this and what may they do" was a JWT
claim plus a raw-SQL lookup. Keeping the two consistent was the source of most
of the operational pain, and a Keycloak upgrade or realm re-import could strand
the database.

The requirement was explicit: keep Elasticsearch, the sequence-splitting worker,
S3/MinIO and the React frontend; drop Flask and Keycloak; fewer moving parts;
RBAC is the foundation.

## Decision

One Django 6.1 project, `agari-platform`, with:

* `config/settings/` — `base` / `dev` / `prod` / `test`, all configuration via
  `django-environ`;
* `apps/*` — `core` (RBAC, errors, pagination, docs), `accounts`, `organisations`,
  `projects`, `pathogens`, `submissions`, `storage`, `activity`, `invites`,
  `search`, `jobs`;
* PostgreSQL through the ORM with migrations, `django.contrib.admin` via Unfold;
* Django REST Framework for the API, preserving the legacy paths, bodies and
  status codes verbatim;
* Django's own auth (`AbstractUser`) instead of an external identity provider,
  with a small Keycloak-compatible OIDC surface for the frontend (ADR 0005);
* one worker process (ADR 0003), one admin, one deployable.

## Consequences

* Role, membership, invitation and email changes are ordinary transactional
  database writes — no cross-service reconciliation, no realm import.
* Migrations, the ORM and `python manage.py check --deploy` replace ad-hoc SQL
  and manual schema handling; the schema is now derived from models.
* One container, one configuration surface (`AGARI_*` + `DATABASE_*` + `EMAIL_*`
  + `OBJECT_STORAGE_*`), one log format, one `/info/health` probe.
* The admin comes for free, so day-two operations (fixing a stuck job, granting
  a role) no longer need SQL.
* The Flask era's bugs are inherited as *contract*: the API shape was frozen by
  the frontend, so the new code has to reproduce things that look wrong
  (`submissions2` spelling, 404 for an invisible project, `whoami.organisation_id`
  as a list). Recorded in [../deviations.md](../deviations.md).
* Anything that only existed in Keycloak's realm (custom mappers, brute-force
  protection, an LDAP federation) is gone. Nothing in the current deployment used
  them, but re-introducing an external IdP later means adding it as a backend,
  not reverting this decision.

## Alternatives considered

* **Keep Flask, replace Keycloak with a drop-in.** Removes the identity service
  but keeps the hand-written SQL, the 3,750-line module and the two-process
  deployment. Most of the pain was the app, not only Keycloak.
* **Django for identity only**, Flask for the API. Keeps two runtimes and two
  configuration systems for no gain: the API had to be touched anyway to stop
  reading Keycloak attributes.
* **FastAPI + SQLAlchemy.** Good API ergonomics, but no admin UI, no migrations,
  no auth/user model, and no groups/permissions to build RBAC on — roughly the
  same amount of code, minus everything Django gives away (ADR 0002, ADR 0006).
* **Django + a hosted IdP** (Auth0, Entra). Adds a vendor dependency and an
  external network path for every login, for a platform that is deployed on
  Kubernetes with its own Postgres.
