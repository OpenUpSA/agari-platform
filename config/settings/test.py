"""Settings used by the test suite.

The suite runs against SQLite by default so it needs no external services, and
uses fast, deterministic hashers.
"""

import os

# Never inherit a developer's .env: the suite asserts on the shipped defaults,
# and a stray DATABASE_URL would point every test at a real database. Set before
# importing base, which is what reads the file.
os.environ["DJANGO_SKIP_DOTENV"] = "1"

from .base import *  # noqa: E402,F403

DEBUG = False
ALLOWED_HOSTS = ["*"]

# Anonymous access to the schema would make the suite's status codes ambiguous.
AGARI_PUBLIC_DOCS = False

# The AGARI admin API (``/admin/stats``, ``/admin/jobs``) keeps its production
# default here on purpose: the suite asserts the legacy contract, and the default
# is what the chart ships. ``tests/test_settings_contract.py`` pins the value.

# SQLite by default, so the suite needs no services. CI sets
# AGARI_TEST_DATABASE_URL to a Postgres server, because production runs
# Postgres and the two differ (JSON lookups, locking, constraint timing).
_test_database_url = os.environ.get("AGARI_TEST_DATABASE_URL", "")
DATABASES = {
    "default": (
        env.db_url_config(_test_database_url)  # noqa: F405
        if _test_database_url
        else {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}
    )
}

PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]

# Never touch a real object store, search cluster or mail server from tests.
OBJECT_STORAGE_ENDPOINT = ""
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}
ELASTICSEARCH_URL = ""
MAILERS = {"default": {"BACKEND": "django.core.mail.backends.locmem.EmailBackend"}}

# Background tasks run inline so tests assert on the effect, not the queue.
TASKS = {
    "default": {
        "BACKEND": "django.tasks.backends.immediate.ImmediateBackend",
        "QUEUES": ["default", "submissions", "search"],
    }
}

LOGGING["root"]["level"] = "WARNING"  # noqa: F405
LOGGING["loggers"]["apps"]["level"] = "WARNING"  # noqa: F405

# WhiteNoise would only warn about the missing STATIC_ROOT on every request.
MIDDLEWARE = [mw for mw in MIDDLEWARE if "whitenoise" not in mw]  # noqa: F405
