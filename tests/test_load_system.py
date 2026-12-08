"""``load_system``: the always-on system seed (pathogens, schemas, index).

This command is what makes a migrated database usable, so the contract that
matters: it works with no arguments at all (the schemas ship with the image),
it is idempotent, a changed schema JSON reaches the database, and a broken
input fails loudly instead of leaving a half-seeded system.
"""

from __future__ import annotations

import json
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from apps.pathogens.models import COLUMN_ORDER_KEY, Pathogen, Schema, with_column_order
from apps.pathogens.system_seed import PACKAGED_SCHEMAS_DIR, PATHOGENS

pytestmark = pytest.mark.django_db


def run(*args: str) -> str:
    out = StringIO()
    call_command("load_system", *args, stdout=out, stderr=out)
    return out.getvalue()


def test_packaged_schemas_seed_a_complete_system_with_no_arguments():
    # No --schemas-dir, no env var: the schemas in the image are the input.
    out = run()

    assert Pathogen.objects.count() == len(PATHOGENS)
    assert Schema.objects.count() == len(PATHOGENS)
    for stem, (name, _) in PATHOGENS.items():
        pathogen = Pathogen.objects.get(name=name)
        assert pathogen.schema is not None, f"{name} has no schema in force"
        assert pathogen.schema.name == stem
        # The stored document is the file, byte for byte (parsed).
        stored = pathogen.schema.schema
        on_disk = json.loads((PACKAGED_SCHEMAS_DIR / f"{stem}.json").read_text())
        assert stored == with_column_order(on_disk), f"{stem} schema drifted from the packaged file"
        # The template order survives jsonb, which sorts object keys.
        assert stored[COLUMN_ORDER_KEY] == list(on_disk["properties"])
    assert f"Loaded {len(PATHOGENS)} pathogens" in out
    # Test settings have no Elasticsearch — that must not fail the seed.
    assert "search index: unavailable" in out


def test_running_it_twice_changes_nothing():
    run()
    before = (
        Pathogen.objects.count(),
        Schema.objects.count(),
        list(Schema.objects.values_list("version", flat=True)),
    )
    run()
    after = (
        Pathogen.objects.count(),
        Schema.objects.count(),
        list(Schema.objects.values_list("version", flat=True)),
    )
    assert before == after


def test_a_changed_schema_reaches_the_database(tmp_path):
    """The bug a plain get_or_create can never fix: schema JSON edited on
    disk after the first run stayed stale forever."""
    for stem in PATHOGENS:
        (tmp_path / f"{stem}.json").write_text(
            json.dumps({"type": "object", "properties": {"isolate_id": {"type": "string"}}})
        )
    # First run with the packaged files, then a corrected copy of one of them.
    run()
    run("--schemas-dir", str(tmp_path))

    cholera = Pathogen.objects.get(name="Cholera").schema
    assert "properties" in cholera.schema
    assert cholera.schema["properties"] == {"isolate_id": {"type": "string"}}

    # …and back: the packaged content wins again on the next default run.
    run()
    on_disk = json.loads((PACKAGED_SCHEMAS_DIR / "cholera.json").read_text())
    assert Pathogen.objects.get(name="Cholera").schema.schema == with_column_order(on_disk)


def test_a_missing_schema_file_fails_the_whole_run(tmp_path):
    for stem in PATHOGENS:
        if stem != "cholera":
            (tmp_path / f"{stem}.json").write_text(json.dumps({"type": "object", "properties": {}}))

    with pytest.raises(CommandError, match="cholera"):
        run("--schemas-dir", str(tmp_path))

    # Nothing half-seeded: the command failed before writing anything.
    assert Pathogen.objects.count() == 0


def test_an_explicitly_empty_schemas_dir_is_refused():
    with pytest.raises(CommandError, match="schemas-dir"):
        run("--schemas-dir", "")


def test_a_nonexistent_directory_is_refused(tmp_path):
    with pytest.raises(CommandError, match="not a directory"):
        run("--schemas-dir", str(tmp_path / "nope"))


def test_a_soft_deleted_pathogen_fails_loudly_instead_of_hitting_the_unique_constraint():
    run()
    Pathogen.objects.get(name="Mpox").delete()  # BaseModel.delete = soft delete

    with pytest.raises(CommandError, match="soft-deleted"):
        run()
