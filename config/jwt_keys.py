"""JWT key material handling.

Deliberately free of Django imports: ``config.settings`` uses it while building
``SIMPLE_JWT``, so it must not depend on settings being loaded yet.

Only asymmetric algorithms need key files. With HS256 (the development default)
the signing key is the Django secret, exactly as in a stock SimpleJWT setup.
"""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey, RSAPublicKey

__all__ = ["JWTKeyError", "key_id", "public_key_from", "read_key"]


class JWTKeyError(RuntimeError):
    """Raised when the configured JWT key material is missing or unusable."""


def read_key(path: str | Path) -> str:
    """Return the contents of a PEM file, or raise :class:`JWTKeyError`."""
    key_path = Path(path)
    try:
        return key_path.read_text()
    except OSError as exc:
        raise JWTKeyError(f"Could not read JWT key file '{key_path}': {exc}") from exc


def public_key_from(pem: str) -> str:
    """Return the public half of ``pem`` as a PEM encoded ``SubjectPublicKeyInfo``.

    Accepts either a public key or a private key: production mounts the private
    key only, and deriving the public half here keeps the two in step instead of
    asking operators to publish a second secret.
    """
    loaded = _load(pem)
    if isinstance(loaded, RSAPrivateKey):
        loaded = loaded.public_key()
    if not isinstance(loaded, RSAPublicKey):
        raise JWTKeyError("Only RSA keys are supported for RS256/RS384/RS512")
    return loaded.public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()


def key_id(public_key_pem: str) -> str:
    """RFC 7638 thumbprint of an RSA public key, used as the JWKS ``kid``.

    Verifiers that are handed our JWKS compute the same value, so they can match
    the ``kid`` we put in a token header without any out-of-band information.
    """
    key = _load(public_key_pem)
    if isinstance(key, RSAPrivateKey):
        key = key.public_key()
    if not isinstance(key, RSAPublicKey):
        raise JWTKeyError("Only RSA keys are supported for RS256/RS384/RS512")

    numbers = key.public_numbers()
    canonical = json.dumps(
        {"e": _b64u(numbers.e), "kty": "RSA", "n": _b64u(numbers.n)},
        separators=(",", ":"),
        sort_keys=True,
    )
    return _b64u_bytes(hashlib.sha256(canonical.encode()).digest())


def _load(pem: str):
    """Load a PEM public or private key, with a readable failure mode."""
    encoded = pem.encode() if isinstance(pem, str) else pem
    try:
        return serialization.load_pem_public_key(encoded)
    except ValueError:
        pass
    try:
        return serialization.load_pem_private_key(encoded, password=None)
    except (ValueError, TypeError) as exc:
        raise JWTKeyError(
            "Could not load a PEM key: pass an RSA private key (PKCS#1 or PKCS#8) "
            "or an RSA public key (SubjectPublicKeyInfo)"
        ) from exc


def _b64u(value: int) -> str:
    length = (value.bit_length() + 7) // 8
    return _b64u_bytes(value.to_bytes(length, "big"))


def _b64u_bytes(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode().rstrip("=")
