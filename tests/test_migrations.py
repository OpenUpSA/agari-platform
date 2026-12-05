"""Every model change ships with its migration.

A model change without a migration (a new enum choice, say) passes every
other test, because the test database is built from the models, and then
drifts from the schema that deploys actually run.
"""

from __future__ import annotations

from io import StringIO

import pytest
from django.core.management import call_command


@pytest.mark.django_db
def test_no_model_change_is_missing_a_migration():
    out = StringIO()
    try:
        call_command("makemigrations", "--check", "--dry-run", stdout=out, stderr=out)
    except SystemExit as exc:  # --check exits 1 when a migration is missing
        pytest.fail(
            f"makemigrations would create a migration:\n{out.getvalue()}\n(exit {exc.code})"
        )
