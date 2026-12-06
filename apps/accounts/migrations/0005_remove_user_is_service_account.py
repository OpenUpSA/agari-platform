from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0004_delete_machine_accounts"),
    ]

    operations = [
        migrations.RemoveField(model_name="user", name="is_service_account"),
    ]
