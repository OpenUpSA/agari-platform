"""Hard delete isolates that re-validation used to soft-delete.

Re-validating a submission soft-deleted its previous isolates, but nothing ever
reads a soft-deleted isolate back and the status, publish and duplicate-ID
queries did not exclude them. They are rows of a superseded TSV run: their
bucket copies were removed at the time, so only the rows remain.
"""

from django.db import migrations


def purge(apps, schema_editor):
    Isolate = apps.get_model("submissions", "Isolate")
    Isolate.objects.filter(deleted_at__isnull=False).delete()


class Migration(migrations.Migration):
    dependencies = [("submissions", "0001_initial")]

    operations = [migrations.RunPython(purge, migrations.RunPython.noop)]
