from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("monitoring", "0002_monitor_ready")]

    operations = [
        migrations.AddIndex(
            model_name="monitor",
            index=models.Index(
                fields=["next_check_at", "id"],
                name="monitoring_due_ready_idx",
                condition=models.Q(
                    ready=True,
                    schedule_mode="cron",
                    status="active",
                    next_check_at__isnull=False,
                ),
            ),
        ),
    ]
