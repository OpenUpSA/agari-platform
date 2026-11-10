"""Release version, read from ``pyproject.toml`` — the single source of truth.

Bump ``[project].version`` there; the API (``/info/version``, ``/info/health``,
``/``) and the OpenAPI schema all report this value.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

_PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"


def _read_version() -> str:
    try:
        with _PYPROJECT.open("rb") as handle:
            return str(tomllib.load(handle)["project"]["version"])
    except (OSError, KeyError, tomllib.TOMLDecodeError):
        # The image ships pyproject.toml; if it is ever absent, report an
        # obvious placeholder rather than crashing at import time.
        return "0+unknown"


VERSION: str = _read_version()
