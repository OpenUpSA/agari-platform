"""``seed_uat_data`` against real Elasticsearch and MinIO: seed, then unseed."""

from __future__ import annotations

from io import StringIO

import pytest
from django.core.management import call_command

from apps.submissions.models import SubmissionFile
from tests.integration.conftest import stored

pytestmark = pytest.mark.django_db


def _run(*args: str) -> str:
    out = StringIO()
    call_command("seed_uat_data", *args, "--force", stdout=out, stderr=out)
    return out.getvalue()


def test_the_uat_seed_fills_storage_and_search_and_unseeding_empties_search(
    live_search, live_storage
):
    output = _run()

    assert "search: synced" in output
    files = list(SubmissionFile.objects.all())
    assert files
    assert all(live_storage.object_exists(file.object_id) for file in files)
    assert stored(live_search), "published UAT isolates are searchable"

    _run("--delete")

    assert stored(live_search) == {}
