from typing import Any

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from monitoring.models import Monitor
from tenancy.models import Workspace
from tenancy.rbac import Capability, require_workspace_permission


MONITOR_FIELDS = {
    "name",
    "url",
    "schedule_mode",
    "cron_expression",
    "starts_at",
    "ends_at",
    "max_checks",
    "timeout_seconds",
    "failure_threshold",
    "expected_status_min",
    "expected_status_max",
}
CRON_ONLY_FIELDS = ("cron_expression", "starts_at", "ends_at", "max_checks")


def _check_data_fields(data: dict) -> None:
    unknown_fields = set(data) - MONITOR_FIELDS
    if unknown_fields:
        fields = ", ".join(sorted(unknown_fields))
        raise TypeError(f"Unsupported monitor fields: {fields}")


def _next_activation_time(monitor: Monitor):
    now = timezone.now()
    if monitor.ends_at and monitor.ends_at <= now:
        return None
    if monitor.max_checks is not None and monitor.completed_checks >= monitor.max_checks:
        return None
    if monitor.starts_at and monitor.starts_at > now:
        return monitor.starts_at
    return now


@transaction.atomic
def create_monitor(*, actor: Any, workspace: Workspace, **data) -> Monitor:
    require_workspace_permission(actor, workspace, Capability.MANAGE_MONITORS)
    _check_data_fields(data)
    if data.get("schedule_mode", Monitor.ScheduleMode.MANUAL) == Monitor.ScheduleMode.MANUAL:
        data.update(
            cron_expression="",
            starts_at=None,
            ends_at=None,
            max_checks=None,
        )
    monitor = Monitor(workspace=workspace, status=Monitor.Status.DRAFT, **data)
    monitor.full_clean()
    monitor.save()
    return monitor


@transaction.atomic
def update_monitor(
    *,
    actor: Any,
    workspace: Workspace,
    monitor: Monitor,
    **data,
) -> Monitor:
    require_workspace_permission(actor, workspace, Capability.MANAGE_MONITORS)
    _check_data_fields(data)
    locked_monitor = Monitor.objects.select_for_update().get(
        pk=monitor.pk,
        workspace=workspace,
    )
    for field, value in data.items():
        setattr(locked_monitor, field, value)
    if locked_monitor.schedule_mode == Monitor.ScheduleMode.MANUAL:
        locked_monitor.cron_expression = ""
        locked_monitor.starts_at = None
        locked_monitor.ends_at = None
        locked_monitor.max_checks = None
        locked_monitor.status = Monitor.Status.DRAFT
        locked_monitor.next_check_at = None
    elif locked_monitor.status == Monitor.Status.ACTIVE:
        locked_monitor.next_check_at = _next_activation_time(locked_monitor)
        if locked_monitor.next_check_at is None:
            locked_monitor.status = Monitor.Status.COMPLETED
    locked_monitor.full_clean()
    update_fields = set(data) | {"status", "next_check_at", "updated_at"}
    if locked_monitor.schedule_mode == Monitor.ScheduleMode.MANUAL:
        update_fields.update(CRON_ONLY_FIELDS)
    locked_monitor.save(update_fields=update_fields)
    return locked_monitor


@transaction.atomic
def pause_monitor(*, actor: Any, workspace: Workspace, monitor: Monitor) -> Monitor:
    require_workspace_permission(actor, workspace, Capability.MANAGE_MONITORS)
    locked_monitor = Monitor.objects.select_for_update().get(
        pk=monitor.pk,
        workspace=workspace,
    )
    if locked_monitor.schedule_mode != Monitor.ScheduleMode.CRON:
        raise ValidationError("Only cron monitors can be paused.")
    if locked_monitor.status != Monitor.Status.ACTIVE:
        raise ValidationError("Only an active monitor can be paused.")
    locked_monitor.status = Monitor.Status.PAUSED
    locked_monitor.next_check_at = None
    locked_monitor.save(update_fields=("status", "next_check_at", "updated_at"))
    return locked_monitor


@transaction.atomic
def resume_monitor(*, actor: Any, workspace: Workspace, monitor: Monitor) -> Monitor:
    require_workspace_permission(actor, workspace, Capability.MANAGE_MONITORS)
    locked_monitor = Monitor.objects.select_for_update().get(
        pk=monitor.pk,
        workspace=workspace,
    )
    if locked_monitor.schedule_mode != Monitor.ScheduleMode.CRON:
        raise ValidationError("Only cron monitors can be activated.")
    if locked_monitor.status not in {Monitor.Status.DRAFT, Monitor.Status.PAUSED}:
        raise ValidationError("This monitor cannot be activated from its current state.")
    locked_monitor.next_check_at = _next_activation_time(locked_monitor)
    locked_monitor.status = (
        Monitor.Status.ACTIVE
        if locked_monitor.next_check_at is not None
        else Monitor.Status.COMPLETED
    )
    locked_monitor.full_clean()
    locked_monitor.save(update_fields=("status", "next_check_at", "updated_at"))
    return locked_monitor
