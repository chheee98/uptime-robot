import django.core.validators
import django.db.models.deletion
import monitoring.models
from django.db import migrations, models


class Migration(migrations.Migration):
    initial = True

    dependencies = [("tenancy", "0001_initial")]

    operations = [
        migrations.CreateModel(
            name="Monitor",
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
                ("name", models.CharField(max_length=160)),
                (
                    "url",
                    models.URLField(
                        max_length=2048,
                        validators=[monitoring.models.validate_monitor_url],
                    ),
                ),
                (
                    "schedule_mode",
                    models.CharField(
                        choices=[("manual", "Manual"), ("cron", "Cron")],
                        default="manual",
                        max_length=10,
                    ),
                ),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("draft", "Draft"),
                            ("active", "Active"),
                            ("paused", "Paused"),
                            ("completed", "Completed"),
                        ],
                        default="draft",
                        max_length=12,
                    ),
                ),
                (
                    "cron_expression",
                    models.CharField(
                        blank=True,
                        help_text="Leave blank to use the workspace default.",
                        max_length=100,
                        validators=[monitoring.models.validate_optional_cron],
                    ),
                ),
                ("starts_at", models.DateTimeField(blank=True, null=True)),
                ("ends_at", models.DateTimeField(blank=True, null=True)),
                (
                    "max_checks",
                    models.PositiveIntegerField(
                        blank=True,
                        null=True,
                        validators=[django.core.validators.MinValueValidator(1)],
                    ),
                ),
                ("completed_checks", models.PositiveIntegerField(default=0)),
                ("next_check_at", models.DateTimeField(blank=True, null=True)),
                (
                    "timeout_seconds",
                    models.PositiveSmallIntegerField(
                        blank=True,
                        help_text="Leave blank to use the workspace default.",
                        null=True,
                        validators=[
                            django.core.validators.MinValueValidator(1),
                            django.core.validators.MaxValueValidator(60),
                        ],
                    ),
                ),
                (
                    "failure_threshold",
                    models.PositiveSmallIntegerField(
                        blank=True,
                        help_text="Leave blank to use the workspace default.",
                        null=True,
                        validators=[
                            django.core.validators.MinValueValidator(1),
                            django.core.validators.MaxValueValidator(100),
                        ],
                    ),
                ),
                (
                    "expected_status_min",
                    models.PositiveSmallIntegerField(
                        default=200,
                        validators=[
                            django.core.validators.MinValueValidator(100),
                            django.core.validators.MaxValueValidator(599),
                        ],
                    ),
                ),
                (
                    "expected_status_max",
                    models.PositiveSmallIntegerField(
                        default=399,
                        validators=[
                            django.core.validators.MinValueValidator(100),
                            django.core.validators.MaxValueValidator(599),
                        ],
                    ),
                ),
                ("last_check_at", models.DateTimeField(blank=True, null=True)),
                (
                    "health",
                    models.CharField(
                        choices=[
                            ("unknown", "Unknown"),
                            ("up", "Up"),
                            ("down", "Down"),
                        ],
                        default="unknown",
                        max_length=10,
                    ),
                ),
                ("consecutive_failures", models.PositiveIntegerField(default=0)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "workspace",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="monitors",
                        to="tenancy.workspace",
                    ),
                ),
            ],
            options={"ordering": ("name", "id")},
        ),
        migrations.CreateModel(
            name="MonitorCheck",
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
                (
                    "execution_mode",
                    models.CharField(
                        choices=[("manual", "Manual"), ("scheduled", "Scheduled")],
                        max_length=10,
                    ),
                ),
                ("scheduled_for", models.DateTimeField()),
                ("checked_at", models.DateTimeField()),
                ("success", models.BooleanField()),
                (
                    "status_code",
                    models.PositiveSmallIntegerField(
                        blank=True,
                        null=True,
                        validators=[
                            django.core.validators.MinValueValidator(100),
                            django.core.validators.MaxValueValidator(599),
                        ],
                    ),
                ),
                ("latency_ms", models.PositiveIntegerField(blank=True, null=True)),
                ("failure_reason", models.CharField(blank=True, max_length=500)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "monitor",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="checks",
                        to="monitoring.monitor",
                    ),
                ),
                (
                    "workspace",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="monitor_checks",
                        to="tenancy.workspace",
                    ),
                ),
            ],
            options={"ordering": ("-checked_at", "-id")},
        ),
        migrations.AddIndex(
            model_name="monitor",
            index=models.Index(
                fields=["status", "next_check_at"],
                name="monitoring_due_idx",
            ),
        ),
        migrations.AddIndex(
            model_name="monitor",
            index=models.Index(
                fields=["workspace", "health"],
                name="monitoring_ws_health_idx",
            ),
        ),
        migrations.AddConstraint(
            model_name="monitor",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("expected_status_min__gte", 100),
                    ("expected_status_min__lte", 599),
                ),
                name="monitor_status_min_range",
            ),
        ),
        migrations.AddConstraint(
            model_name="monitor",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("expected_status_max__gte", 100),
                    ("expected_status_max__lte", 599),
                ),
                name="monitor_status_max_range",
            ),
        ),
        migrations.AddConstraint(
            model_name="monitor",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("expected_status_min__lte", models.F("expected_status_max"))
                ),
                name="monitor_status_order",
            ),
        ),
        migrations.AddConstraint(
            model_name="monitor",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("timeout_seconds__isnull", True),
                    ("timeout_seconds__range", (1, 60)),
                    _connector="OR",
                ),
                name="monitor_timeout_range",
            ),
        ),
        migrations.AddConstraint(
            model_name="monitor",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("failure_threshold__isnull", True),
                    ("failure_threshold__range", (1, 100)),
                    _connector="OR",
                ),
                name="monitor_failure_threshold_range",
            ),
        ),
        migrations.AddConstraint(
            model_name="monitor",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("max_checks__isnull", True),
                    ("max_checks__gte", 1),
                    _connector="OR",
                ),
                name="monitor_max_checks_positive",
            ),
        ),
        migrations.AddConstraint(
            model_name="monitor",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("max_checks__isnull", True),
                    ("completed_checks__lte", models.F("max_checks")),
                    _connector="OR",
                ),
                name="monitor_completed_within_max",
            ),
        ),
        migrations.AddConstraint(
            model_name="monitor",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("ends_at__isnull", True),
                    ("starts_at__isnull", True),
                    ("ends_at__gt", models.F("starts_at")),
                    _connector="OR",
                ),
                name="monitor_date_range_order",
            ),
        ),
        migrations.AddIndex(
            model_name="monitorcheck",
            index=models.Index(
                fields=["workspace", "-checked_at"],
                name="monitoring_ws_checked_idx",
            ),
        ),
        migrations.AddIndex(
            model_name="monitorcheck",
            index=models.Index(
                fields=["monitor", "-checked_at"],
                name="monitoring_mon_checked_idx",
            ),
        ),
        migrations.AddConstraint(
            model_name="monitorcheck",
            constraint=models.UniqueConstraint(
                fields=("monitor", "scheduled_for"),
                name="monitoring_unique_monitor_slot",
            ),
        ),
        migrations.AddConstraint(
            model_name="monitorcheck",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("status_code__isnull", True),
                    ("status_code__range", (100, 599)),
                    _connector="OR",
                ),
                name="monitor_check_status_range",
            ),
        ),
    ]
