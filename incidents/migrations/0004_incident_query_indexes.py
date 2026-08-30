from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("incidents", "0003_incident_automatic_closure")]

    operations = [
        migrations.AddIndex(
            model_name="incident",
            index=models.Index(
                fields=["workspace", "-opened_at"],
                name="incidents_ws_active_idx",
                condition=models.Q(closed_at__isnull=True),
            ),
        ),
        migrations.AddIndex(
            model_name="incident",
            index=models.Index(
                fields=["auto_close_due_at", "id"],
                name="incidents_auto_close_idx",
                condition=models.Q(
                    recovered_at__isnull=False,
                    acknowledged_at__isnull=True,
                    closed_at__isnull=True,
                    auto_close_due_at__isnull=False,
                ),
            ),
        ),
    ]
