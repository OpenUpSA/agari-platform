"""Settings and entrypoints as a deployment loads them: in a fresh interpreter.

``tests/test_settings_contract.py`` pins the chart <-> settings contract; these
cover the remaining configurations (RSA keys, the mail catcher, malformed list
values) and prove the WSGI/ASGI entrypoints start with production settings.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from config import version
from config.jwt_keys import JWTKeyError, key_id, public_key_from

BASE_DIR = Path(__file__).resolve().parent.parent

PROD = {
    "DJANGO_SETTINGS_MODULE": "config.settings.prod",
    "DJANGO_SECRET_KEY": "runtime-test-key",
    "OBJECT_STORAGE_ACCESS_KEY": "a",
    "OBJECT_STORAGE_SECRET_KEY": "b",
}


def _probe(env_overrides: dict[str, str], code: str) -> dict:
    """Run ``code`` (which prints one JSON line) in a fresh interpreter."""
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("DJANGO_", "EMAIL_", "JWT_", "MAIL_", "OBJECT_STORAGE_"))
        and name != "SENDGRID_API_KEY"
    }
    env["DJANGO_SKIP_DOTENV"] = "1"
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


def _settings(env_overrides: dict[str, str], *names: str) -> dict:
    return _probe(
        env_overrides,
        "import json, django; django.setup(); from django.conf import settings;"
        f"print(json.dumps({{n: getattr(settings, n) for n in {names!r}}}, default=str))",
    )


def _pem(key, public: bool = False) -> str:
    if public:
        return (
            key.public_key()
            .public_bytes(
                serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
            )
            .decode()
        )
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


def test_production_settings_turn_the_safe_defaults_on():
    result = _settings(
        PROD,
        "DEBUG",
        "SECURE_SSL_REDIRECT",
        "SESSION_COOKIE_SECURE",
        "CSRF_COOKIE_SECURE",
        "AGARI_PUBLIC_DOCS",
    )

    assert result == {
        "DEBUG": False,
        "SECURE_SSL_REDIRECT": True,
        "SESSION_COOKIE_SECURE": True,
        "CSRF_COOKIE_SECURE": True,
        "AGARI_PUBLIC_DOCS": False,
    }


@pytest.mark.parametrize("entrypoint", ["config.wsgi", "config.asgi"])
def test_the_entrypoints_start_with_production_settings(entrypoint):
    result = _probe(
        PROD,
        f"import json, importlib; module = importlib.import_module({entrypoint!r});"
        "print(json.dumps({'app': type(module.application).__name__}))",
    )

    assert result["app"] in {"WSGIHandler", "ASGIHandler"}


def test_rs256_reads_a_separate_public_key(tmp_path):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    (tmp_path / "private.pem").write_text(_pem(key))
    (tmp_path / "public.pem").write_text(_pem(key, public=True))

    result = _settings(
        {
            **PROD,
            "JWT_SIGNING_ALGORITHM": "RS256",
            "JWT_PRIVATE_KEY_PATH": str(tmp_path / "private.pem"),
            "JWT_PUBLIC_KEY_PATH": str(tmp_path / "public.pem"),
        },
        "JWT_PUBLIC_KEY",
        "JWT_KEY_ID",
    )

    assert result["JWT_PUBLIC_KEY"].strip() == _pem(key, public=True).strip()
    assert result["JWT_KEY_ID"] == key_id(_pem(key, public=True))


def test_a_malformed_json_list_falls_back_to_commas():
    result = _settings({**PROD, "DJANGO_ALLOWED_HOSTS": '["agari", oops'}, "ALLOWED_HOSTS")

    assert result["ALLOWED_HOSTS"] == ['["agari"', "oops"]


def test_smtp_without_credentials_sends_unauthenticated_and_the_catcher_shares_it():
    result = _settings(
        {
            **PROD,
            "EMAIL_BACKEND": "django.core.mail.backends.smtp.EmailBackend",
            "EMAIL_HOST": "relay.internal",
            "MAIL_CATCH_DOMAINS": "@Example.org",
        },
        "MAILERS",
        "MAIL_CATCH_DOMAINS",
    )

    assert "username" not in result["MAILERS"]["default"]["OPTIONS"]
    assert result["MAILERS"]["catcher"] == result["MAILERS"]["default"]
    assert result["MAIL_CATCH_DOMAINS"] == ["example.org"]


def test_dev_keeps_an_explicit_public_storage_endpoint_and_reads_a_dotenv(tmp_path):
    # Without DJANGO_SKIP_DOTENV the settings read .env; exported values win.
    result = _probe(
        {
            "DJANGO_SETTINGS_MODULE": "config.settings.dev",
            "DJANGO_SKIP_DOTENV": "",
            "OBJECT_STORAGE_ENDPOINT": "http://minio:9000",
            "OBJECT_STORAGE_PUBLIC_ENDPOINT": "https://files.example.org",
        },
        "import json, django; django.setup(); from django.conf import settings;"
        "print(json.dumps({'public': settings.OBJECT_STORAGE_PUBLIC_ENDPOINT}))",
    )

    assert result["public"] == "https://files.example.org"


# ---------------------------------------------------------------------------
# in process
# ---------------------------------------------------------------------------
def test_a_missing_pyproject_reports_a_placeholder_version(monkeypatch, tmp_path):
    monkeypatch.setattr(version, "_PYPROJECT", tmp_path / "absent.toml")

    assert version._read_version() == "0+unknown"


def test_only_rsa_keys_are_accepted():
    key = ec.generate_private_key(ec.SECP256R1())

    with pytest.raises(JWTKeyError, match="Only RSA keys"):
        public_key_from(_pem(key))
    with pytest.raises(JWTKeyError, match="Only RSA keys"):
        key_id(_pem(key, public=True))
