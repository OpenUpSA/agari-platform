"""JWT key material, the JWKS document and the ``kid`` header.

The React client, Song and Score all discover verification keys from
``/protocol/openid-connect/certs`` — that is where Keycloak exposed them. These
tests pin the contract that replaced it: an empty key set for the symmetric
development default, a single RSA key with a stable ``kid`` for production, and
tokens whose header names that same key.
"""

from __future__ import annotations

import base64
import hashlib
import json
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from config.jwt_keys import JWTKeyError, key_id, public_key_from, read_key

BASE_DIR = Path(__file__).resolve().parent.parent
JWKS_PATH = "/protocol/openid-connect/certs"


# ---------------------------------------------------------------------------
# Key material for the tests
# ---------------------------------------------------------------------------
@lru_cache(maxsize=1)
def _rsa_key_pair() -> tuple[str, str]:
    """A throwaway 2048-bit key pair, generated once per test session."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()
    return private_pem, public_key_from(private_pem)


def _expected_thumbprint(public_pem: str) -> str:
    """RFC 7638 thumbprint, implemented here from the spec rather than reused."""
    numbers = serialization.load_pem_public_key(public_pem.encode()).public_numbers()

    def b64(value: int) -> str:
        return (
            base64.urlsafe_b64encode(value.to_bytes((value.bit_length() + 7) // 8, "big"))
            .decode()
            .rstrip("=")
        )

    canonical = f'{{"e":"{b64(numbers.e)}","kty":"RSA","n":"{b64(numbers.n)}"}}'
    return (
        base64.urlsafe_b64encode(hashlib.sha256(canonical.encode()).digest()).decode().rstrip("=")
    )


@pytest.fixture
def rs256(settings) -> dict[str, str]:
    """Switch the platform to RS256 with the generated key pair."""
    private_pem, public_pem = _rsa_key_pair()
    kid = _expected_thumbprint(public_pem)
    settings.JWT_SIGNING_ALGORITHM = "RS256"
    settings.JWT_PRIVATE_KEY = private_pem
    settings.JWT_PUBLIC_KEY = public_pem
    settings.JWT_KEY_ID = kid
    settings.SIMPLE_JWT = {
        **settings.SIMPLE_JWT,
        "ALGORITHM": "RS256",
        "SIGNING_KEY": private_pem,
        "VERIFYING_KEY": public_pem,
    }
    yield {"private_pem": private_pem, "public_pem": public_pem, "kid": kid}


# ---------------------------------------------------------------------------
# config.jwt_keys
# ---------------------------------------------------------------------------
def test_public_key_is_derived_from_the_private_key():
    private_pem, public_pem = _rsa_key_pair()

    assert public_key_from(private_pem) == public_pem
    assert public_key_from(public_pem) == public_pem
    assert public_pem.startswith("-----BEGIN PUBLIC KEY-----")


def test_key_id_is_the_rfc7638_thumbprint_of_the_public_key():
    private_pem, public_pem = _rsa_key_pair()

    assert key_id(public_pem) == _expected_thumbprint(public_pem)
    # Deriving the public half must not change the key id.
    assert key_id(private_pem) == key_id(public_pem)


def test_read_key_reports_a_missing_file():
    with pytest.raises(JWTKeyError, match="Could not read JWT key file"):
        read_key("/nonexistent/jwt.pem")


@pytest.mark.parametrize("value", ["", "not-a-pem", "-----BEGIN PUBLIC KEY-----\nnope\n"])
def test_unusable_key_material_is_rejected(value):
    with pytest.raises(JWTKeyError, match="Could not load a PEM key"):
        public_key_from(value)


def test_rs256_without_a_key_file_fails_fast_at_startup(tmp_path):
    """A production deployment must not boot with an unusable signing key."""
    env = {
        "PATH": "/usr/bin:/bin",
        "DJANGO_SETTINGS_MODULE": "config.settings.test",
        "JWT_SIGNING_ALGORITHM": "RS256",
        "JWT_PRIVATE_KEY_PATH": str(tmp_path / "absent.pem"),
    }
    result = subprocess.run(
        [sys.executable, "-c", "import django; django.setup()"],
        cwd=BASE_DIR,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0
    assert "Could not read JWT key file" in result.stderr


# ---------------------------------------------------------------------------
# /protocol/openid-connect/certs
# ---------------------------------------------------------------------------
def test_jwks_is_empty_for_the_symmetric_default(api):
    response = api.get(JWKS_PATH)

    assert response.status_code == 200
    # HS256 keys must never be published.
    assert response.json() == {"keys": []}


def test_jwks_publishes_the_rs256_key(api, rs256):
    response = api.get(JWKS_PATH)

    assert response.status_code == 200
    keys = response.json()["keys"]
    assert len(keys) == 1
    assert keys[0]["kty"] == "RSA"
    assert keys[0]["alg"] == "RS256"
    assert keys[0]["use"] == "sig"
    assert keys[0]["kid"] == rs256["kid"] == _expected_thumbprint(rs256["public_pem"])
    assert keys[0]["e"] == "AQAB"


def test_openid_configuration_points_at_the_jwks(api):
    payload = api.get("/.well-known/openid-configuration").json()

    assert payload["jwks_uri"].endswith(JWKS_PATH)
    assert "RS256" in payload["id_token_signing_alg_values_supported"]


# ---------------------------------------------------------------------------
# Token headers
# ---------------------------------------------------------------------------
def _header(token: str) -> dict[str, str]:
    encoded = token.split(".")[0]
    padded = encoded + "=" * (-len(encoded) % 4)
    return json.loads(base64.urlsafe_b64decode(padded))


def test_rs256_tokens_carry_the_jwks_kid_and_verify_with_the_published_key(rs256, user_factory):
    from apps.accounts.tokens import AgariRefreshToken

    user = user_factory("rs256@example.org")
    token = str(AgariRefreshToken.for_user(user))

    header = _header(token)
    assert header["alg"] == "RS256"
    assert header["kid"] == rs256["kid"]

    # A verifier rebuilds the key from the JWKS document alone, as Song does.
    jwks_key = {"kty": "RSA", "e": "AQAB", "kid": rs256["kid"], "n": _jwk_n(rs256["public_pem"])}
    decoded = jwt.decode(
        token,
        key=jwt.algorithms.RSAAlgorithm.from_jwk(json.dumps(jwks_key)),
        algorithms=["RS256"],
        audience=None,
        issuer=None,
    )
    assert decoded["sub"] == str(user.pk)


def test_access_tokens_minted_by_the_login_endpoint_also_carry_the_kid(api, rs256, user_factory):
    user = user_factory("rs256-login@example.org")

    from apps.invites.services import create_login_link

    code = create_login_link(email=user.email, redirect_uri=None).token
    response = api.post(
        "/protocol/openid-connect/token",
        {"grant_type": "authorization_code", "client_id": "dms", "code": code},
    )

    assert response.status_code == 200
    body = response.json()
    assert _header(body["access_token"])["kid"] == rs256["kid"]
    assert _header(body["refresh_token"])["kid"] == rs256["kid"]
    assert _header(body["id_token"])["kid"] == rs256["kid"]


def test_rs256_tokens_authenticate_against_the_api(api, rs256, user_factory):
    """End to end: mint with the private key, verify with the public key."""
    from apps.accounts.tokens import AgariRefreshToken

    user = user_factory("rs256-api@example.org")
    access = str(AgariRefreshToken.for_user(user).access_token)

    response = api.get("/info/whoami", HTTP_AUTHORIZATION=f"Bearer {access}")

    assert response.status_code == 200
    assert response.json()["email"] == "rs256-api@example.org"


def test_hs256_tokens_have_no_kid_header(api, user_factory):
    """With no published key there is nothing for a ``kid`` to point at."""
    from apps.accounts.tokens import AgariRefreshToken

    user = user_factory("hs256@example.org")
    token = str(AgariRefreshToken.for_user(user))

    header = _header(token)
    assert header["alg"] == "HS256"
    assert "kid" not in header


def test_tokens_signed_with_the_previous_key_are_rejected(api, rs256, user_factory, settings):
    """Rotating the key pair invalidates tokens minted with the previous one."""
    from apps.accounts.tokens import AgariRefreshToken

    user = user_factory("rotate@example.org")
    access = str(AgariRefreshToken.for_user(user).access_token)
    authorization = "Bearer " + access

    assert api.get("/info/whoami", HTTP_AUTHORIZATION=authorization).status_code == 200

    rotated = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    rotated_pem = rotated.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()
    settings.SIMPLE_JWT = {
        **settings.SIMPLE_JWT,
        "SIGNING_KEY": rotated_pem,
        "VERIFYING_KEY": public_key_from(rotated_pem),
    }
    # The backend is derived from the *current* settings, not cached at import.
    settings.JWT_KEY_ID = key_id(public_key_from(rotated_pem))

    response = api.get("/info/whoami", HTTP_AUTHORIZATION=authorization)

    assert response.status_code == 401


def _jwk_n(public_pem: str) -> str:
    numbers = serialization.load_pem_public_key(public_pem.encode()).public_numbers()
    return (
        base64.urlsafe_b64encode(numbers.n.to_bytes((numbers.n.bit_length() + 7) // 8, "big"))
        .decode()
        .rstrip("=")
    )
