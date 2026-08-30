from ipaddress import ip_address
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import F, Q

from tenancy.models import Workspace, validate_cron_expression


def validate_monitor_url(value: str) -> None:
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValidationError("Enter a valid HTTP or HTTPS URL.")
    if parsed.username or parsed.password:
        raise ValidationError("URL credentials are not allowed.")

    hostname = parsed.hostname.rstrip(".").lower()
    if hostname == "localhost" or hostname.endswith(".localhost"):
        if settings.MONITOR_ALLOW_LOOPBACK_TARGETS:
            return
        raise ValidationError("Local network targets are not allowed.")
    if hostname in {"metadata.google.internal", "metadata.google.internal."}:
        raise ValidationError("Cloud metadata targets are not allowed.")
    try:
        address = ip_address(hostname)
    except ValueError:
        return
    if address.is_loopback and settings.MONITOR_ALLOW_LOOPBACK_TARGETS:
        return
    if not address.is_global:
        raise ValidationError("Private or local network targets are not allowed.")


def validate_optional_cron(value: str) -> None:
    if value:
        validate_cron_expression(value)


class Monitor(models.Model):
    class ScheduleMode(models.TextChoices):
        MANUAL = "manual", "Manual"
        CRON = "cron", "Cron"

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        ACTIVE = "active", "Active"
        PAUSED = "paused", "Paused"
        COMPLETED = "completed", "Completed"

    class Health(models.TextChoices):
        UNKNOWN = "unknown", "Unknown"
        UP = "up", "Up"
        DOWN = "down", "Down"

    workspace = models.ForeignKey(
        Workspace,
        on_delete=models.CASCADE,
        related_name="monitors",
    )
    ready = models.BooleanField(
        default=True,
        help_text="Include this URL in workspace monitoring actions.",
    )
    name = models.CharField(max_length=160)
    url = models.URLField(max_length=2048, validators=[validate_monitor_url])
    schedule_mode = models.CharField(
        max_length=10,
        choices=ScheduleMode,
        default=ScheduleMode.MANUAL,
    )
    status = models.CharField(
        max_length=12,
        choices=Status,
        default=Status.DRAFT,
    )
    cron_expression = models.CharField(
        max_length=100,
        blank=True,
        validators=[validate_optional_cron],
        help_text="Leave blank to use the workspace default.",
    )
    starts_at = models.DateTimeField(blank=True, null=True)
    ends_at = models.DateTimeField(blank=True, null=True)
    max_checks = models.PositiveIntegerField(
        blank=True,
        null=True,
        validators=[MinValueValidator(1)],
    )
    completed_checks = models.PositiveIntegerField(default=0)
    next_check_at = models.DateTimeField(blank=True, null=True)
    timeout_seconds = models.PositiveSmallIntegerField(
        blank=True,
        null=True,
        validators=[MinValueValidator(1), MaxValueValidator(60)],
        help_text="Leave blank to use the workspace default.",
    )
    failure_threshold = models.PositiveSmallIntegerField(
        blank=True,
        null=True,
        validators=[MinValueValidator(1), MaxValueValidator(100)],
        help_text="Leave blank to use the workspace default.",
    )
    expected_status_min = models.PositiveSmallIntegerField(
        default=200,
        validators=[MinValueValidator(100), MaxValueValidator(599)],
    )
    expected_status_max = models.PositiveSmallIntegerField(
        default=399,
        validators=[MinValueValidator(100), MaxValueValidator(599)],
    )
    last_check_at = models.DateTimeField(blank=True, null=True)
    health = models.CharField(
        max_length=10,
        choices=Health,
        default=Health.UNKNOWN,
    )
    consecutive_failures = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("name", "id")
        constraints = [
            models.CheckConstraint(
                condition=Q(expected_status_min__gte=100)
                & Q(expected_status_min__lte=599),
                name="monitor_status_min_range",
            ),
            models.CheckConstraint(
                condition=Q(expected_status_max__gte=100)
                & Q(expected_status_max__lte=599),
                name="monitor_status_max_range",
            ),
            models.CheckConstraint(
                condition=Q(expected_status_min__lte=F("expected_status_max")),
                name="monitor_status_order",
            ),
            models.CheckConstraint(
                condition=Q(timeout_seconds__isnull=True)
                | Q(timeout_seconds__range=(1, 60)),
                name="monitor_timeout_range",
            ),
            models.CheckConstraint(
                condition=Q(failure_threshold__isnull=True)
                | Q(failure_threshold__range=(1, 100)),
                name="monitor_failure_threshold_range",
            ),
            models.CheckConstraint(
                condition=Q(max_checks__isnull=True) | Q(max_checks__gte=1),
                name="monitor_max_checks_positive",
            ),
            models.CheckConstraint(
                condition=Q(max_checks__isnull=True)
                | Q(completed_checks__lte=F("max_checks")),
                name="monitor_completed_within_max",
            ),
            models.CheckConstraint(
                condition=Q(ends_at__isnull=True)
                | Q(starts_at__isnull=True)
                | Q(ends_at__gt=F("starts_at")),
                name="monitor_date_range_order",
            ),
        ]
        indexes = [
            models.Index(
                fields=("status", "next_check_at"),
                name="monitoring_due_idx",
            ),
            models.Index(
                fields=("workspace", "health"),
                name="monitoring_ws_health_idx",
            ),
            models.Index(
                fields=("next_check_at", "id"),
                condition=Q(
                    ready=True,
                    schedule_mode="cron",
                    status="active",
                    next_check_at__isnull=False,
                ),
                name="monitoring_due_ready_idx",
            ),
        ]

    def __str__(self) -> str:
        return self.name

    @property
    def effective_cron_expression(self) -> str:
        return self.cron_expression or self.workspace.default_cron_expression

    @property
    def effective_timeout_seconds(self) -> int:
        return self.timeout_seconds or self.workspace.default_request_timeout_seconds

    @property
    def effective_failure_threshold(self) -> int:
        return self.failure_threshold or self.workspace.default_failure_threshold

    def clean(self) -> None:
        super().clean()
        errors = {}
        if (
            self.expected_status_min is not None
            and self.expected_status_max is not None
            and self.expected_status_min > self.expected_status_max
        ):
            errors["expected_status_max"] = "Must be greater than or equal to the minimum."
        if self.starts_at and self.ends_at and self.ends_at <= self.starts_at:
            errors["ends_at"] = "Must be later than the start date."
        if self.max_checks is not None and self.completed_checks > self.max_checks:
            errors["max_checks"] = "Cannot be less than the completed check count."
        if self.schedule_mode == self.ScheduleMode.CRON:
            try:
                validate_cron_expression(self.effective_cron_expression)
            except ValidationError as exc:
                errors["cron_expression"] = exc.messages
        elif self.schedule_mode == self.ScheduleMode.MANUAL:
            if self.cron_expression:
                errors["cron_expression"] = "Manual monitors do not use cron."
            if self.starts_at or self.ends_at or self.max_checks is not None:
                errors["schedule_mode"] = (
                    "Manual monitors cannot have automatic schedule limits."
                )
        if errors:
            raise ValidationError(errors)


class MonitorCheck(models.Model):
    class ExecutionMode(models.TextChoices):
        MANUAL = "manual", "Manual"
        SCHEDULED = "scheduled", "Scheduled"

    workspace = models.ForeignKey(
        Workspace,
        on_delete=models.CASCADE,
        related_name="monitor_checks",
    )
    monitor = models.ForeignKey(
        Monitor,
        on_delete=models.CASCADE,
        related_name="checks",
    )
    execution_mode = models.CharField(max_length=10, choices=ExecutionMode)
    scheduled_for = models.DateTimeField()
    checked_at = models.DateTimeField()
    success = models.BooleanField()
    status_code = models.PositiveSmallIntegerField(
        blank=True,
        null=True,
        validators=[MinValueValidator(100), MaxValueValidator(599)],
    )
    latency_ms = models.PositiveIntegerField(blank=True, null=True)
    failure_reason = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-checked_at", "-id")
        constraints = [
            models.UniqueConstraint(
                fields=("monitor", "scheduled_for"),
                name="monitoring_unique_monitor_slot",
            ),
            models.CheckConstraint(
                condition=Q(status_code__isnull=True)
                | Q(status_code__range=(100, 599)),
                name="monitor_check_status_range",
            ),
        ]
        indexes = [
            models.Index(
                fields=("workspace", "-checked_at"),
                name="monitoring_ws_checked_idx",
            ),
            models.Index(
                fields=("monitor", "-checked_at"),
                name="monitoring_mon_checked_idx",
            ),
        ]

    def __str__(self) -> str:
        outcome = "up" if self.success else "down"
        return f"{self.monitor} at {self.checked_at}: {outcome}"

    def clean(self) -> None:
        super().clean()
        if self.monitor_id and self.workspace_id != self.monitor.workspace_id:
            raise ValidationError({"workspace": "Must match the monitor workspace."})
