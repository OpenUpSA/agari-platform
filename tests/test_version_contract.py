"""The release version: one source of truth, valid semver, reported by the API."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

from django.conf import settings
from django.test import Client

from config.version import VERSION

BASE_DIR = Path(__file__).resolve().parent.parent

#: Strict semver: MAJOR.MINOR.PATCH, optional pre-release and build parts.
SEMVER = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")


def _pyproject_version() -> str:
    with (BASE_DIR / "pyproject.toml").open("rb") as handle:
        return str(tomllib.load(handle)["project"]["version"])


def test_pyproject_version_is_semver():
    version = _pyproject_version()
    assert SEMVER.match(version), f"{version!r} is not a semver version"


def test_app_reads_the_pyproject_version():
    assert VERSION == _pyproject_version()
    assert VERSION != "0+unknown", "pyproject.toml could not be read at runtime"


def test_settings_and_schema_report_the_release_version():
    assert settings.VERSION == VERSION
    assert settings.SPECTACULAR_SETTINGS["VERSION"] == settings.VERSION


def test_version_is_reported_by_the_api():
    client = Client()

    assert client.get("/info/version").json() == {"version": settings.VERSION}
    health = client.get("/info/health")
    assert health.status_code == 200
    assert health.json() == {"status": "healthy", "version": settings.VERSION}
    assert client.get("/").json()["version"] == settings.VERSION
