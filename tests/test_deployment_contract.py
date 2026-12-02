"""Contract tests for the deployment assets (Helm chart and Compose).

These read the assets as text/YAML, so they run where Helm and Docker are not
installed. They cover the failures that only appear in a real cluster — a
database image the application refuses to talk to, or a first administrator that
is never created — which a request-level test suite cannot see.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml
from django.db.backends.postgresql.features import DatabaseFeatures as PostgresFeatures

BASE_DIR = Path(__file__).resolve().parent.parent
CHART_DIR = BASE_DIR / "deploy" / "helm" / "agari"
TEMPLATES_DIR = CHART_DIR / "templates"
COMPOSE = BASE_DIR / "deploy" / "docker" / "compose.yaml"


def _chart_values() -> dict:
    return yaml.safe_load((CHART_DIR / "values.yaml").read_text())


def _postgres_major(tag: str) -> int:
    """PostgreSQL major version of an image tag such as ``17-alpine``."""
    match = re.search(r"\d+", str(tag).strip('"'))
    assert match, f"unparsable PostgreSQL image tag: {tag!r}"
    return int(match.group())


# ---------------------------------------------------------------------------
# Database version
# ---------------------------------------------------------------------------


def test_the_bundled_postgres_is_new_enough_for_django():
    """Django 6.1 refuses to connect to PostgreSQL < 15."""
    minimum = PostgresFeatures.minimum_database_version[0]
    tag = _chart_values()["postgresql"]["image"]["tag"]
    assert _postgres_major(tag) >= minimum, (
        f"the chart bundles postgres:{tag}; Django requires {minimum}+, "
        "so every pod would crash with NotSupportedError"
    )


def test_compose_uses_a_supported_postgres():
    """The local stack must be usable too: same floor as the chart."""
    minimum = PostgresFeatures.minimum_database_version[0]
    services = yaml.safe_load(COMPOSE.read_text())["services"]
    image = services["postgres"]["image"]
    assert _postgres_major(image.split(":", 1)[1]) >= minimum, (
        f"compose runs {image}; Django requires PostgreSQL {minimum}+"
    )


# ---------------------------------------------------------------------------
# First administrator
# ---------------------------------------------------------------------------


def test_the_first_admin_is_created_by_the_migration_hook():
    script = (TEMPLATES_DIR / "migrate-job.yaml").read_text()
    assert "bootstrap_admin" in script
    assert '{{ include "agari.bootstrapArgs" . }}' in script
    # The group has to exist before the account is added to it.
    assert script.index("sync_roles") < script.index("bootstrap_admin")


def test_the_admin_step_is_skipped_without_an_email():
    """No default administrator: an install that sets nothing creates nothing."""
    assert _chart_values()["bootstrap"]["adminEmail"] == ""
    lines = (TEMPLATES_DIR / "migrate-job.yaml").read_text().splitlines()
    guard = next(
        i
        for i, line in enumerate(lines)
        if line.strip() == "{{- if .Values.bootstrap.adminEmail }}"
    )
    command = next(i for i, line in enumerate(lines) if "bootstrap_admin" in line)
    end = next(i for i, line in enumerate(lines) if i > command and line.strip() == "{{- end }}")
    assert guard < command < end, "bootstrap_admin must sit inside the adminEmail guard"


def test_the_admin_password_comes_from_a_secret_key():
    script = (TEMPLATES_DIR / "migrate-job.yaml").read_text()
    assert "AGARI_ADMIN_EMAIL" in script
    assert re.search(
        r"name: AGARI_ADMIN_PASSWORD\s*\n\s+valueFrom:\s*\n\s+secretKeyRef:\s*\n"
        r'\s+name: \{\{ include "agari\.secretName" \. \}\}\n\s+key: adminPassword\n\s+optional: true',
        script,
    ), "a missing adminPassword must not block the Job, and it must come from the release Secret"
    # A value in the Secret is used without extra flags; the flags exist for
    # `existingSecret`, whose contents the chart cannot read.
    condition = next(
        line
        for line in script.splitlines()
        if line.strip().startswith("{{- if or") and "adminPassword" in line
    )
    assert ".Values.secret.adminPassword" in condition
    assert ".Values.bootstrap.setPassword" in condition
    assert ".Values.bootstrap.resetPassword" in condition


def test_the_chart_renders_the_admin_password_key():
    from tests.test_settings_contract import _secret_yaml_keys

    assert "adminPassword" in _secret_yaml_keys()


def test_compose_creates_the_first_admin_the_same_way():
    """Compose has no `if .Values...`; the equivalent guard is a shell test."""
    script = "\n".join(yaml.safe_load(COMPOSE.read_text())["services"]["migrate"]["command"])
    assert "manage.py migrate" in script
    assert "bootstrap_admin" in script
    assert 'if [ -n "$AGARI_ADMIN_EMAIL" ]' in script, "an unset email must skip the step"

    environment = yaml.safe_load(COMPOSE.read_text())["services"]["migrate"]["environment"]
    for key in ("AGARI_ADMIN_EMAIL", "AGARI_ADMIN_PASSWORD"):
        assert key in environment, f"{key} must be passed through from the host"
        assert environment[key] == f"${{{key}:-}}", f"{key} must default to empty, not fail"


# ---------------------------------------------------------------------------
# System seed
# ---------------------------------------------------------------------------


def test_the_system_seed_runs_after_migrate_in_both_deploy_paths():
    """Pathogens + schemas are not fixture data: both assets must run
    `manage.py load_system` right after migrate — otherwise a deployment has
    no pathogens to select until someone runs a seed by hand."""
    assets = {
        "helm migrate Job": (TEMPLATES_DIR / "migrate-job.yaml").read_text(),
        "compose migrate service": "\n".join(
            yaml.safe_load(COMPOSE.read_text())["services"]["migrate"]["command"]
        ),
    }
    for name, script in assets.items():
        assert "manage.py load_system" in script, f"{name} never loads the system seed"
        assert script.index("manage.py migrate") < script.index("manage.py load_system"), (
            f"{name}: load_system must run after migrate"
        )


# ---------------------------------------------------------------------------
# Documentation
# ---------------------------------------------------------------------------


def test_the_postgres_floor_is_documented():
    """The legacy folio-db ran 14, so this has to be stated where operators look."""
    minimum = PostgresFeatures.minimum_database_version[0]
    for path in [
        BASE_DIR / "docs" / "deployment.md",
        CHART_DIR / "README.md",
        BASE_DIR / ".env.example",
    ]:
        text = path.read_text()
        assert f"PostgreSQL {minimum}" in text, f"{path.name} does not state the PostgreSQL floor"
