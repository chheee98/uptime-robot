from datetime import timedelta

from django.conf import settings
from django.db import migrations, models


def set_existing_auto_close_deadlines(apps, schema_editor):
    Incident = apps.get_model("incidents", "Incident")
    for incident in Incident.objects.filter(
        recovered_at__isnull=False,
        acknowledged_at__isnull=True,
        closed_at__isnull=True,
    ).select_related("workspace"):
        incident.auto_close_due_at = incident.recovered_at + timedelta(
            minutes=incident.workspace.incident_auto_close_minutes
        )
        incident.save(update_fields=("auto_close_due_at",))


class Migration(migrations.Migration):
    dependencies = [
        ("incidents", "0002_notificationdelivery"),
        ("monitoring", "0002_monitor_ready"),
        ("tenancy", "0002_workspace_incident_auto_close_minutes"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="incident",
            name="incident_close_after_ack_recovery",
        ),
        migrations.AddField(
            model_name="incident",
            name="auto_close_due_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="incident",
            name="auto_close_task_id",
            field=models.CharField(blank=True, db_index=True, max_length=255),
        ),
        migrations.AddField(
            model_name="incident",
            name="auto_closed_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.RunPython(
            set_existing_auto_close_deadlines,
            migrations.RunPython.noop,
        ),
        migrations.AddConstraint(
            model_name="incident",
            constraint=models.CheckConstraint(
                condition=models.Q(closed_at__isnull=True)
                | models.Q(recovered_at__isnull=False),
                name="incident_close_requires_recovery",
            ),
        ),
        migrations.AddConstraint(
            model_name="incident",
            constraint=models.CheckConstraint(
                condition=models.Q(closed_at__isnull=True)
                | models.Q(acknowledged_at__isnull=False)
                | models.Q(auto_closed_at__isnull=False),
                name="incident_close_has_resolution",
            ),
        ),
        migrations.AddConstraint(
            model_name="incident",
            constraint=models.CheckConstraint(
                condition=models.Q(auto_closed_at__isnull=True)
                | (
                    models.Q(acknowledged_at__isnull=True)
                    & models.Q(closed_at__isnull=False)
                    & models.Q(auto_close_due_at__isnull=False)
                    & models.Q(auto_closed_at__gte=models.F("auto_close_due_at"))
                ),
                name="incident_auto_close_after_due",
            ),
        ),
        migrations.AddConstraint(
            model_name="incident",
            constraint=models.CheckConstraint(
                condition=models.Q(closed_at__isnull=True)
                | (
                    models.Q(closed_at__gte=models.F("recovered_at"))
                    & (
                        models.Q(acknowledged_at__isnull=True)
                        | models.Q(closed_at__gte=models.F("acknowledged_at"))
                    )
                    & (
                        models.Q(auto_closed_at__isnull=True)
                        | models.Q(closed_at__gte=models.F("auto_closed_at"))
                    )
                ),
                name="incident_close_after_resolution",
            ),
        ),
    ]
