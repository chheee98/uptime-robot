from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.utils import timezone

from monitoring.models import Monitor, MonitorCheck
from tenancy.models import Workspace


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
                condition=Q(closed_at__isnull=True)
                | (
                    Q(acknowledged_at__isnull=False)
                    & Q(recovered_at__isnull=False)
                    & Q(closed_at__gte=models.F("acknowledged_at"))
                    & Q(closed_at__gte=models.F("recovered_at"))
                ),
                name="incident_close_after_ack_recovery",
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
        if self.closed_at and not (self.acknowledged_at and self.recovered_at):
            errors["closed_at"] = (
                "An incident can close only after acknowledgment and recovery."
            )
        if errors:
            raise ValidationError(errors)
