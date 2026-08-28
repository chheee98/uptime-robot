# Generated for the Phase 5 incident lifecycle.

import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("monitoring", "0002_monitor_ready"),
        ("tenancy", "0001_initial"),
    ]

    operations = [
        migrations.CreateModel(
            name="Incident",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("opened_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("acknowledged_at", models.DateTimeField(blank=True, null=True)),
                ("recovered_at", models.DateTimeField(blank=True, null=True)),
                ("closed_at", models.DateTimeField(blank=True, null=True)),
                ("failure_summary", models.CharField(max_length=500)),
                (
                    "workflow_task_id",
                    models.CharField(blank=True, db_index=True, max_length=255),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "acknowledged_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="acknowledged_incidents",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "monitor",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="incidents",
                        to="monitoring.monitor",
                    ),
                ),
                (
                    "trigger_check",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="triggered_incidents",
                        to="monitoring.monitorcheck",
                    ),
                ),
                (
                    "workspace",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="incidents",
                        to="tenancy.workspace",
                    ),
                ),
            ],
            options={
                "ordering": ("-opened_at", "-id"),
                "indexes": [
                    models.Index(
                        fields=["workspace", "-opened_at"],
                        name="incidents_ws_opened_idx",
                    ),
                    models.Index(
                        fields=["monitor", "recovered_at"],
                        name="incidents_mon_recovery_idx",
                    ),
                ],
                "constraints": [
                    models.UniqueConstraint(
                        condition=models.Q(("recovered_at__isnull", True)),
                        fields=("monitor",),
                        name="incidents_one_unrecovered_per_monitor",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("acknowledged_at__isnull", True),
                            ("acknowledged_at__gte", models.F("opened_at")),
                            _connector="OR",
                        ),
                        name="incident_ack_after_open",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("recovered_at__isnull", True),
                            ("recovered_at__gte", models.F("opened_at")),
                            _connector="OR",
                        ),
                        name="incident_recovery_after_open",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("closed_at__isnull", True),
                            models.Q(
                                ("acknowledged_at__isnull", False),
                                ("recovered_at__isnull", False),
                                ("closed_at__gte", models.F("acknowledged_at")),
                                ("closed_at__gte", models.F("recovered_at")),
                            ),
                            _connector="OR",
                        ),
                        name="incident_close_after_ack_recovery",
                    ),
                ],
            },
        ),
    ]
