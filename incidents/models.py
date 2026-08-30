from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.utils import timezone

from monitoring.models import Monitor, MonitorCheck
from tenancy.models import EmailNotificationChannel, Workspace


class Incident(models.Model):
    class State(models.TextChoices):
        OPEN = "open", "Open"
        ACKNOWLEDGED = "acknowledged", "Acknowledged"
        RECOVERED_AWAITING_ACKNOWLEDGMENT = (
            "recovered_awaiting_acknowledgment",
            "Recovered, awaiting acknowledgment",
        )
        CLOSED = "closed", "Closed"

    workspace = models.ForeignKey(
        Workspace,
        on_delete=models.CASCADE,
        related_name="incidents",
    )
    monitor = models.ForeignKey(
        Monitor,
        on_delete=models.CASCADE,
        related_name="incidents",
    )
    trigger_check = models.ForeignKey(
        MonitorCheck,
        blank=True,
        null=True,
        on_delete=models.SET_NULL,
        related_name="triggered_incidents",
    )
    opened_at = models.DateTimeField(default=timezone.now)
    acknowledged_at = models.DateTimeField(blank=True, null=True)
    acknowledged_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        blank=True,
        null=True,
        on_delete=models.SET_NULL,
        related_name="acknowledged_incidents",
    )
    recovered_at = models.DateTimeField(blank=True, null=True)
    closed_at = models.DateTimeField(blank=True, null=True)
    auto_close_due_at = models.DateTimeField(blank=True, null=True)
    auto_closed_at = models.DateTimeField(blank=True, null=True)
    auto_close_task_id = models.CharField(max_length=255, blank=True, db_index=True)
    failure_summary = models.CharField(max_length=500)
    workflow_task_id = models.CharField(max_length=255, blank=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-opened_at", "-id")
        constraints = [
            models.UniqueConstraint(
                fields=("monitor",),
                condition=Q(recovered_at__isnull=True),
                name="incidents_one_unrecovered_per_monitor",
            ),
            models.CheckConstraint(
                condition=Q(acknowledged_at__isnull=True)
                | Q(acknowledged_at__gte=models.F("opened_at")),
                name="incident_ack_after_open",
            ),
            models.CheckConstraint(
                condition=Q(recovered_at__isnull=True)
                | Q(recovered_at__gte=models.F("opened_at")),
                name="incident_recovery_after_open",
            ),
            models.CheckConstraint(
                condition=Q(closed_at__isnull=True) | Q(recovered_at__isnull=False),
                name="incident_close_requires_recovery",
            ),
            models.CheckConstraint(
                condition=Q(closed_at__isnull=True)
                | Q(acknowledged_at__isnull=False)
                | Q(auto_closed_at__isnull=False),
                name="incident_close_has_resolution",
            ),
            models.CheckConstraint(
                condition=Q(auto_closed_at__isnull=True)
                | (
                    Q(acknowledged_at__isnull=True)
                    & Q(closed_at__isnull=False)
                    & Q(auto_close_due_at__isnull=False)
                    & Q(auto_closed_at__gte=models.F("auto_close_due_at"))
                ),
                name="incident_auto_close_after_due",
            ),
            models.CheckConstraint(
                condition=Q(closed_at__isnull=True)
                | (
                    Q(closed_at__gte=models.F("recovered_at"))
                    & (
                        Q(acknowledged_at__isnull=True)
                        | Q(closed_at__gte=models.F("acknowledged_at"))
                    )
                    & (
                        Q(auto_closed_at__isnull=True)
                        | Q(closed_at__gte=models.F("auto_closed_at"))
                    )
                ),
                name="incident_close_after_resolution",
            ),
        ]
        indexes = [
            models.Index(
                fields=("workspace", "-opened_at"),
                name="incidents_ws_opened_idx",
            ),
            models.Index(
                fields=("monitor", "recovered_at"),
                name="incidents_mon_recovery_idx",
            ),
            models.Index(
                fields=("workspace", "-opened_at"),
                condition=Q(closed_at__isnull=True),
                name="incidents_ws_active_idx",
            ),
            models.Index(
                fields=("auto_close_due_at", "id"),
                condition=Q(
                    recovered_at__isnull=False,
                    acknowledged_at__isnull=True,
                    closed_at__isnull=True,
                    auto_close_due_at__isnull=False,
                ),
                name="incidents_auto_close_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.monitor}: {self.get_state_display()}"

    @property
    def state(self) -> str:
        if self.closed_at is not None:
            return self.State.CLOSED
        if self.recovered_at is not None and self.acknowledged_at is None:
            return self.State.RECOVERED_AWAITING_ACKNOWLEDGMENT
        if self.acknowledged_at is not None:
            return self.State.ACKNOWLEDGED
        return self.State.OPEN

    def get_state_display(self) -> str:
        return self.State(self.state).label

    def clean(self) -> None:
        super().clean()
        errors = {}
        if self.monitor_id and self.workspace_id != self.monitor.workspace_id:
            errors["workspace"] = "Must match the monitor workspace."
        if self.trigger_check_id:
            if self.trigger_check.monitor_id != self.monitor_id:
                errors["trigger_check"] = "Must belong to the incident monitor."
            elif self.trigger_check.workspace_id != self.workspace_id:
                errors["trigger_check"] = "Must belong to the incident workspace."
        if bool(self.acknowledged_at) != bool(self.acknowledged_by_id):
            errors["acknowledged_by"] = (
                "Acknowledgment time and acknowledging user must be set together."
            )
        if self.auto_closed_at:
            if self.acknowledged_at:
                errors["auto_closed_at"] = (
                    "An automatically closed incident cannot also be acknowledged."
                )
            if not self.auto_close_due_at or self.auto_closed_at < self.auto_close_due_at:
                errors["auto_closed_at"] = (
                    "Automatic closure cannot occur before its deadline."
                )
        if self.closed_at:
            if not self.recovered_at:
                errors["closed_at"] = "An incident can close only after recovery."
            elif not (self.acknowledged_at or self.auto_closed_at):
                errors["closed_at"] = (
                    "Closure requires acknowledgment or automatic closure."
                )
        if errors:
            raise ValidationError(errors)


class NotificationDelivery(models.Model):
    class MessageKind(models.TextChoices):
        OPENED = "opened", "Incident opened"
        RECOVERED = "recovered", "Incident recovered"

    class State(models.TextChoices):
        PENDING = "pending", "Pending"
        RETRYING = "retrying", "Retrying"
        SENT = "sent", "Sent"
        FAILED = "failed", "Failed"

    workspace = models.ForeignKey(
        Workspace,
        on_delete=models.CASCADE,
        related_name="notification_deliveries",
    )
    incident = models.ForeignKey(
        Incident,
        on_delete=models.CASCADE,
        related_name="deliveries",
    )
    channel = models.ForeignKey(
        EmailNotificationChannel,
        blank=True,
        null=True,
        on_delete=models.SET_NULL,
        related_name="notification_deliveries",
    )
    channel_id_snapshot = models.PositiveBigIntegerField()
    channel_name = models.CharField(max_length=120)
    recipient = models.EmailField()
    message_kind = models.CharField(max_length=12, choices=MessageKind)
    state = models.CharField(
        max_length=12,
        choices=State,
        default=State.PENDING,
    )
    attempt_count = models.PositiveIntegerField(default=0)
    message_id = models.CharField(max_length=255, unique=True)
    task_id = models.CharField(max_length=255, blank=True, db_index=True)
    last_attempt_at = models.DateTimeField(blank=True, null=True)
    sent_at = models.DateTimeField(blank=True, null=True)
    last_error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("created_at", "id")
        constraints = [
            models.UniqueConstraint(
                fields=("incident", "channel_id_snapshot", "message_kind"),
                name="incident_unique_delivery_kind",
            ),
            models.CheckConstraint(
                condition=Q(state="sent", sent_at__isnull=False)
                | ~Q(state="sent"),
                name="delivery_sent_has_timestamp",
            ),
        ]
        indexes = [
            models.Index(
                fields=("workspace", "-created_at"),
                name="delivery_ws_created_idx",
            ),
            models.Index(
                fields=("state", "created_at"),
                name="delivery_state_created_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.get_message_kind_display()} to {self.recipient}"

    def clean(self) -> None:
        super().clean()
        errors = {}
        if self.incident_id and self.workspace_id != self.incident.workspace_id:
            errors["workspace"] = "Must match the incident workspace."
        if self.channel_id and self.channel.workspace_id != self.workspace_id:
            errors["channel"] = "Must belong to the delivery workspace."
        if self.state == self.State.SENT and self.sent_at is None:
            errors["sent_at"] = "Sent deliveries require a sent timestamp."
        if errors:
            raise ValidationError(errors)
