# syntax=docker/dockerfile:1
#
# AGARI platform image. One image serves three roles:
#
#   web      -> gunicorn (default CMD)
#   worker   -> python manage.py agari_worker      (see deploy/helm chart)
#   migrate  -> python manage.py migrate           (see deploy/helm chart)
#
# Layers are ordered so that a code change only re-runs the `COPY . .` steps.

# ---------------------------------------------------------------------------
# Stage 1 — resolve the locked dependency set and build a virtualenv
# ---------------------------------------------------------------------------
FROM python:3.13-slim AS builder

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /src

# `uv` is only needed while building; installing it with pip avoids depending on
# a second base image.
RUN pip install --no-cache-dir uv

# Dependency manifests first: this layer is cached until the lock file changes.
COPY pyproject.toml uv.lock ./

# `uv export` writes the fully pinned, hash-checked runtime set (no dev/test
# groups, no project itself); pip then installs it into a self-contained venv.
RUN uv export --frozen --no-dev --no-emit-project --output-file /tmp/requirements.txt \
    && python -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir --require-hashes -r /tmp/requirements.txt

# ---------------------------------------------------------------------------
# Stage 2 — runtime
# ---------------------------------------------------------------------------
FROM python:3.13-slim AS runtime

# libpq5 is the only system library psycopg[binary] still needs; curl backs the
# container healthcheck.
RUN apt-get update \
    && apt-get install --yes --no-install-recommends libpq5 curl \
    && rm -rf /var/lib/apt/lists/*

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH" \
    DJANGO_SETTINGS_MODULE=config.settings.prod \
    PORT=8000

RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin agari

WORKDIR /app

COPY --from=builder /opt/venv /opt/venv
COPY --chown=agari:agari . .

# Collect static files at build time so the runtime never needs write access to
# the image: WhiteNoise serves them straight from the manifest store. The dummy
# credentials only satisfy the production settings' required-variable checks.
RUN DJANGO_SECRET_KEY=build-time-only \
    OBJECT_STORAGE_ACCESS_KEY=build-time-only \
    OBJECT_STORAGE_SECRET_KEY=build-time-only \
    python manage.py check \
    && DJANGO_SECRET_KEY=build-time-only \
       OBJECT_STORAGE_ACCESS_KEY=build-time-only \
       OBJECT_STORAGE_SECRET_KEY=build-time-only \
       python manage.py collectstatic --noinput

USER agari

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD curl -fsS "http://127.0.0.1:${PORT}/info/health" || exit 1

# gthread (not a fork-per-request model) is the right class here: the workload is
# I/O bound (Postgres, S3, Elasticsearch) and the views are synchronous.
CMD ["gunicorn", "config.wsgi:application", \
     "--bind", "0.0.0.0:8000", \
     "--worker-class", "gthread", \
     "--workers", "3", \
     "--threads", "4", \
     "--timeout", "120", \
     "--graceful-timeout", "30", \
     "--access-logfile", "-", \
     "--error-logfile", "-"]
