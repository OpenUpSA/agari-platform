"""Contract tests between the deployment assets and the settings.

The Helm chart, ``.env.example`` and ``config/settings`` all have to agree on
environment *variable* names. A typo would not break anything at import time; it
would simply be ignored in production, which is exactly the class of bug that is
expensive to find. These tests read the chart templates as text so they also run
where Helm is not installed.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

BASE_DIR = Path(__file__).resolve().parent.parent
TEMPLATES = BASE_DIR / "deploy" / "helm" / "agari" / "templates"
SETTINGS_DIR = BASE_DIR / "config" / "settings"

# Set by the image for unbuffered logs; not read by Django.
NON_DJANGO_ENV = {"PYTHONUNBUFFERED"}

SECRET_KEY_REF_RE = re.compile(r"secretKeyRef:\s*\n\s*name:[^\n]*\n\s*key:\s*([A-Za-z0-9_.\-]+)")


def _chart_env_names() -> set[str]:
    """Every environment variable the chart hands to the containers."""
    text = (TEMPLATES / "_helpers.tpl").read_text()
    configmap = set(re.findall(r"^([A-Z][A-Z0-9_]*):", text, re.M))
    secret = set(re.findall(r"^\s*- name: ([A-Z][A-Z0-9_]*)", text, re.M))
    return configmap | secret


def _settings_source() -> str:
    return "\n".join(path.read_text() for path in sorted(SETTINGS_DIR.glob("*.py")))


def _secret_yaml_keys() -> set[str]:
    """The keys the chart-managed Secret renders (indented under stringData)."""
    text = (TEMPLATES / "secret.yaml").read_text()
    string_data = text.split("stringData:", 1)[1]
    return set(re.findall(r"^  ([A-Za-z0-9_.\-]+):", string_data, re.M))


def _mailer(env_overrides: dict[str, str]) -> dict:
    """Read the configured mailer in a fresh interpreter with a clean env."""
    code = (
        "import json, django; django.setup();"
        "from django.core.mail import get_connection;"
        "from django.conf import settings;"
        "connection = get_connection();"
        "print(json.dumps({"
        "'backend': type(connection).__name__,"
        "'mailers': settings.MAILERS,"
        "'host': getattr(connection, 'host', None),"
        "'port': getattr(connection, 'port', None),"
        "'use_tls': getattr(connection, 'use_tls', None),"
        "'username': getattr(connection, 'username', None),"
        "}))"
    )
    env = dict(os.environ)
    for name in (
        "EMAIL_BACKEND",
        "EMAIL_HOST",
        "EMAIL_PORT",
        "EMAIL_HOST_USER",
        "EMAIL_HOST_PASSWORD",
        "EMAIL_USE_TLS",
        "EMAIL_USE_SSL",
        "SENDGRID_API_KEY",
    ):
        env.pop(name, None)
    env["DJANGO_SETTINGS_MODULE"] = "config.settings.dev"
    env.update(env_overrides)
    proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
        [sys.executable, "-c", code],
        cwd=BASE_DIR,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _process_env_overrides_email() -> bool:
    """True when the shell that runs the suite exports mailer settings.

    A ``.env`` cannot skew this: the test settings disable dotenv loading
    (``DJANGO_SKIP_DOTENV``), so only a real exported variable counts.
    """
    return any(name in os.environ for name in ("EMAIL_BACKEND", "EMAIL_HOST", "SENDGRID_API_KEY"))


# ---------------------------------------------------------------------------
# Chart <-> settings
# ---------------------------------------------------------------------------


def test_every_chart_environment_variable_is_read_by_settings():
    source = _settings_source()
    unread = sorted(name for name in _chart_env_names() - NON_DJANGO_ENV if name not in source)
    assert unread == [], f"chart sets variables the settings never read: {unread}"


def test_secret_keys_referenced_by_templates_are_rendered():
    rendered = _secret_yaml_keys()
    referenced = set()
    for path in TEMPLATES.glob("*"):
        referenced |= set(SECRET_KEY_REF_RE.findall(path.read_text()))
    assert referenced
    assert referenced <= rendered, f"missing from secret.yaml: {referenced - rendered}"


def test_optional_secret_keys_do_not_block_startup():
    """Every key the README calls optional must be marked optional in the chart."""
    text = "\n".join(p.read_text() for p in TEMPLATES.glob("*"))
    optional = set(re.findall(r"key:\s*([A-Za-z0-9_.\-]+)\s*\n\s*optional: true", text))
    assert optional == {
        "elasticsearchPassword",
        "keycloakClientSecret",
        "sendgridApiKey",
        "emailPassword",
        "adminPassword",
    }


def test_rs256_signing_refuses_to_render_without_a_private_key():
    """The key is a mounted file, so a missing one must fail at render time."""
    text = (TEMPLATES / "secret.yaml").read_text()
    guard = re.search(r"{{- if include \"agari\.jwtEnabled\" \. }}\n(.*?)\n{{- end }}", text, re.S)
    assert guard, "secret.yaml must guard the RSA key with agari.jwtEnabled"
    body = guard.group(1)
    assert "jwt-private-key.pem" in body
    assert 'required "secret.jwtPrivateKey' in body, (
        "an RS* deployment without a key would leave the pods in CreateContainerConfigError"
    )
    # The condition must be the algorithm, not the presence of a value: guarding
    # on the value is what let an RS* install render without a key.
    assert "{{- if .Values.secret.jwtPrivateKey }}" not in text


# ---------------------------------------------------------------------------
# Mailers
# ---------------------------------------------------------------------------


def test_emails_go_to_the_console_by_default():
    if _process_env_overrides_email():  # pragma: no cover - developer specific
        pytest.skip(".env configures email; the default cannot be observed")
    result = _mailer({})
    assert result["mailers"]["default"]["BACKEND"].endswith("console.EmailBackend")


def test_smtp_backend_reads_the_individual_settings():
    result = _mailer(
        {
            "EMAIL_BACKEND": "django.core.mail.backends.smtp.EmailBackend",
            "EMAIL_HOST": "smtp.example.org",
            "EMAIL_PORT": "2525",
            "EMAIL_HOST_USER": "agari",
            "EMAIL_HOST_PASSWORD": "s3cret",
            "EMAIL_USE_TLS": "true",
        }
    )
    assert result["host"] == "smtp.example.org"
    assert result["port"] == 2525
    assert result["use_tls"] is True
    assert result["username"] == "agari"
    assert result["mailers"]["default"]["OPTIONS"]["password"] == "s3cret"


def test_sendgrid_api_key_wins_over_the_configured_backend():
    result = _mailer(
        {
            "SENDGRID_API_KEY": "SG.not-a-real-key",
            "EMAIL_BACKEND": "django.core.mail.backends.console.EmailBackend",
            "EMAIL_HOST": "example.org",
        }
    )
    assert result["host"] == "smtp.sendgrid.net"
    assert result["port"] == 587
    assert result["username"] == "apikey"


def test_smtp_configuration_passes_djangos_system_checks():
    env = dict(os.environ)
    env.update(
        {
            "DJANGO_SETTINGS_MODULE": "config.settings.prod",
            "DJANGO_SECRET_KEY": "contract-test-key",
            "OBJECT_STORAGE_ACCESS_KEY": "a",
            "OBJECT_STORAGE_SECRET_KEY": "b",
            "EMAIL_BACKEND": "django.core.mail.backends.smtp.EmailBackend",
            "EMAIL_HOST": "smtp.example.org",
            "EMAIL_PORT": "587",
            "EMAIL_HOST_USER": "agari",
            "EMAIL_HOST_PASSWORD": "s3cret",
            "EMAIL_USE_TLS": "true",
        }
    )
    proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
        [sys.executable, "manage.py", "check"],
        cwd=BASE_DIR,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


# ---------------------------------------------------------------------------
# List settings
# ---------------------------------------------------------------------------

LIST_SETTINGS = ("ALLOWED_HOSTS", "CSRF_TRUSTED_ORIGINS", "CORS_ALLOWED_ORIGINS")


def _settings_probe(env_overrides: dict[str, str], names: tuple[str, ...]) -> dict:
    """Read settings in a fresh interpreter with a clean env.

    Every list setting is passed explicitly, so a developer's ``.env`` cannot
    change what the test observes (the environment wins over the file).
    """
    code = (
        "import json, django; django.setup();"
        "from django.conf import settings;"
        f"print(json.dumps({{name: getattr(settings, name) for name in {names!r}}}))"
    )
    env = dict(os.environ)
    for name in ("DJANGO_ALLOWED_HOSTS", "DJANGO_CSRF_TRUSTED_ORIGINS", "CORS_ALLOWED_ORIGINS"):
        env.pop(name, None)
    env.update(
        {
            "DJANGO_SETTINGS_MODULE": "config.settings.prod",
            "DJANGO_SECRET_KEY": "contract-test-key",
            "OBJECT_STORAGE_ACCESS_KEY": "a",
            "OBJECT_STORAGE_SECRET_KEY": "b",
        }
    )
    env.update(env_overrides)
    proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
        [sys.executable, "-c", code],
        cwd=BASE_DIR,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_list_settings_accept_the_json_the_chart_renders():
    """The chart renders lists with ``toJson``; ``django-environ`` cannot read that."""
    result = _settings_probe(
        {
            "DJANGO_ALLOWED_HOSTS": '["agari","agari.default.svc","agari.example.org"]',
            "DJANGO_CSRF_TRUSTED_ORIGINS": '["https://agari.example.org"]',
            "CORS_ALLOWED_ORIGINS": '["https://app.example.org"]',
        },
        LIST_SETTINGS,
    )
    assert result["ALLOWED_HOSTS"] == ["agari", "agari.default.svc", "agari.example.org"]
    assert result["CSRF_TRUSTED_ORIGINS"] == ["https://agari.example.org"]
    assert result["CORS_ALLOWED_ORIGINS"] == ["https://app.example.org"]


def test_list_settings_accept_comma_separated_values():
    """``.env`` files are easier to write as ``a,b``; both forms must work."""
    result = _settings_probe(
        {
            "DJANGO_ALLOWED_HOSTS": "agari, agari.example.org",
            "DJANGO_CSRF_TRUSTED_ORIGINS": "https://agari.example.org",
            "CORS_ALLOWED_ORIGINS": "",
        },
        LIST_SETTINGS,
    )
    assert result["ALLOWED_HOSTS"] == ["agari", "agari.example.org"]
    assert result["CSRF_TRUSTED_ORIGINS"] == ["https://agari.example.org"]
    assert result["CORS_ALLOWED_ORIGINS"] == []


def test_the_chart_renders_list_settings_as_json():
    """If the chart stops using ``toJson``, the helper above is still correct."""
    text = (TEMPLATES / "_helpers.tpl").read_text()
    for include in ("agari.allowedHosts", "agari.csrfTrustedOrigins", "agari.corsAllowedOrigins"):
        assert f'include "{include}" . | quote' in text
    assert text.count("| toJson") >= 3


# ---------------------------------------------------------------------------
# Service accounts
# ---------------------------------------------------------------------------

SERVICE_ACCOUNT_SETTINGS = (
    "KEYCLOAK_SERVICE_ACCOUNT_ROLE",
    "KEYCLOAK_SERVICE_ACCOUNT_ROLES",
)


def test_service_account_settings_have_working_defaults():
    """An install that never sets them still signs machine clients in."""
    result = _settings_probe({}, SERVICE_ACCOUNT_SETTINGS)
    assert result["KEYCLOAK_SERVICE_ACCOUNT_ROLE"] == "agari-service-account"
    assert result["KEYCLOAK_SERVICE_ACCOUNT_ROLES"] == {}


def test_service_account_roles_accept_the_json_the_chart_renders():
    result = _settings_probe(
        {
            "KEYCLOAK_SERVICE_ACCOUNT_ROLES": '{"song": ["score-reader"], "score": "report-reader"}',
        },
        SERVICE_ACCOUNT_SETTINGS,
    )
    assert result["KEYCLOAK_SERVICE_ACCOUNT_ROLES"] == {
        "song": ["score-reader"],
        "score": ["report-reader"],
    }


def test_service_account_roles_accept_client_equals_role_pairs():
    result = _settings_probe(
        {"KEYCLOAK_SERVICE_ACCOUNT_ROLES": "song=score-reader, score=report-reader"},
        SERVICE_ACCOUNT_SETTINGS,
    )
    assert result["KEYCLOAK_SERVICE_ACCOUNT_ROLES"] == {
        "song": ["score-reader"],
        "score": ["report-reader"],
    }


def test_a_malformed_service_account_roles_value_fails_at_startup():
    """A silently ignored override would grant the wrong permissions."""
    with pytest.raises(AssertionError):
        _settings_probe({"KEYCLOAK_SERVICE_ACCOUNT_ROLES": "song"}, SERVICE_ACCOUNT_SETTINGS)


def test_a_deployment_without_a_mail_relay_passes_system_checks():
    """``mail.E001`` is an error, and would fail the chart's migrate hook Job."""
    env = dict(os.environ)
    env.update(
        {
            "DJANGO_SETTINGS_MODULE": "config.settings.prod",
            "DJANGO_SECRET_KEY": "contract-test-key",
            "OBJECT_STORAGE_ACCESS_KEY": "a",
            "OBJECT_STORAGE_SECRET_KEY": "b",
            "EMAIL_BACKEND": "django.core.mail.backends.console.EmailBackend",
        }
    )
    env.pop("SENDGRID_API_KEY", None)
    proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
        [sys.executable, "manage.py", "check"],
        cwd=BASE_DIR,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_the_legacy_admin_json_api_is_on_by_default():
    """The dashboard calls ``/admin/stats``; the Flask service always served it."""
    from django.conf import settings

    from apps.jobs import urls as jobs_urls

    assert settings.AGARI_EXPOSE_ADMIN_API is True
    assert jobs_urls.ENABLED is True


def test_the_admin_json_api_can_be_switched_off():
    from django.http import Http404

    from apps.jobs.urls import _hidden

    with pytest.raises(Http404):
        _hidden(None)
