# 0003 — Background work on `django-tasks-db`, with one worker for every queue

* Status: accepted
* Scope: `config/settings`, `apps/submissions/tasks.py`, `apps/search/tasks.py`,
  `apps/core/management/commands/agari_worker.py`

## Context

The sequence splitter was a bespoke polling loop: `agari-folio/jobs.py` inserted
rows into a `jobs` table and `worker.py` claimed the next one with
`SELECT … FOR UPDATE SKIP LOCKED`, ran `check_for_sequence_data()` /
`bulk_send_to_elastic()`, and flipped the row to `done` or `failed`. It worked,
but every caller had to know the row format, retries did not exist, and
`/admin/jobs` rendered the raw table.

Django 6.1 ships `django.tasks` — a task-queue API with pluggable backends,
configured through `TASKS` — plus the database backend and
`django-tasks-db`'s worker, which claims rows from a `DBTaskResult` table with
the same `SKIP LOCKED` approach, adds retries, timeouts and typed results.

## Decision

Use `django.tasks` with the **database** backend, and run every queue in one
worker process.

* `TASKS["default"]` (`DATABASE` backend, `QUEUES: [default, submissions,
  search]`) is the single configuration for enqueuing and processing.
* Tasks are declared with `@task(queue_name=…)` in `apps/submissions/tasks.py`
  (the sequence splitter) and `apps/search/tasks.py` (index maintenance).
* Long-running work stays *outside* the request: the API enqueues and answers,
  exactly as the legacy code did with `add_job()`.
* `manage.py agari_worker` runs the worker for all configured queues.
* `/admin/jobs` reads `DBTaskResult` through
  [`apps/jobs/compat.py`](../../apps/jobs/compat.py), which maps Django task
  statuses onto the legacy vocabulary (`pending`, `in_progress`, `done`, `failed`)
  and renames columns, so the dashboard's JSON shape is unchanged.

The database backend was chosen over a broker because the platform already has
Postgres, the jobs are minutes-long bioinformatics batches rather than thousands
of small messages, and the legacy system's transactional guarantees (a job is
only visible once its submission row is committed) are preserved.

## Consequences

* No new moving part: no Redis, no RabbitMQ, no separate broker to back up. The
  queue is transactional with the data it references.
* Retries, timeouts and result storage come from the framework instead of
  hand-written `mark_job_failed()` calls; failures keep their traceback.
* Tasks can run in-process (`ImmediateBackend`) in tests, so the suite asserts on
  effects rather than on a queue; `dev` keeps the database backend and
  `deploy/docker/compose.yaml` runs a `worker` service next to `web`, so local
  behaviour matches the cluster.
* Long jobs hold a database connection while claiming work, which is fine at this
  scale but means the worker must not be scaled to hundreds of replicas.
* Two task functions per unit of work: the `@task`-decorated one for the worker
  and a `*_now` alias for synchronous callers (tests, management commands). The
  indirection is intentional — `django.tasks` rejects a `module_path` that points
  at a closure or a wrapped function, so tasks are module-level.
* `manage.py agari_worker` exists because `django_tasks_db`'s `db_worker` takes
  `--queue-name` as a *comma-separated* value; passing the flag repeatedly — the
  natural guess — silently keeps only the last queue and produces a worker that
  runs forever without ever seeing its work. The command reads the queues from
  `TASKS`, so settings remain the single source of truth.

## Alternatives considered

* **Celery + Redis/RabbitMQ.** More features (routing, beat, flower), but adds a
  broker, a second result store and a deployment to operate — against the
  "fewer moving parts" requirement.
* **Keep the hand-written `jobs` table.** Zero migration risk, but it means
  maintaining claim/retry/status code forever, and it is exactly the kind of
  code the framework now provides and tests.
* **`django-rq` / `huey`.** Both are fine libraries, both need Redis or a
  separate storage layer, and neither removes the broker.
* **A separate service (the existing `maestro`/`arranger` charts) doing the
  splitting.** Those services stay in the stack, but moving the *Folio-side*
  work there would mean a second API surface over the same tables — the very
  coupling this migration is removing.
