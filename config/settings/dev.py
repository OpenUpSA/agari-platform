"""Local development settings."""

from .base import *  # noqa: F403
from .base import env

DEBUG = True
ALLOWED_HOSTS = ["*"]

# Local development talks to plain HTTP services and a Vite dev server.
CORS_ALLOW_ALL_ORIGINS = True
CSRF_TRUSTED_ORIGINS = env("DJANGO_CSRF_TRUSTED_ORIGINS", default=[])

INTERNAL_IPS = ["127.0.0.1"]

# The API schema and Swagger UI are open in development, as they were in Flask.
AGARI_PUBLIC_DOCS = True

# Emails are printed to the console by default (see the mailer setup in
# `base.py`). Put `EMAIL_BACKEND` (plus `EMAIL_HOST`/`EMAIL_HOST_USER`/
# `EMAIL_HOST_PASSWORD`) or `SENDGRID_API_KEY` in `.env` to send them for real.

# Presigned URLs should point at the browser reachable MinIO host in dev.
if not OBJECT_STORAGE_PUBLIC_ENDPOINT:  # noqa: F405
    OBJECT_STORAGE_PUBLIC_ENDPOINT = OBJECT_STORAGE_ENDPOINT  # noqa: F405
