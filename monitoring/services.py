from datetime import timedelta
from typing import Any
from uuid import uuid4

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from monitoring.models import Monitor
from tenancy.models import Workspace
from tenancy.rbac import Capability, require_workspace_permission


MONITOR_FIELDS = {
    "ready",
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
    if not locked_monitor.ready and locked_monitor.status == Monitor.Status.ACTIVE:
        locked_monitor.status = Monitor.Status.PAUSED
        locked_monitor.next_check_at = None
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
def remove_monitor(
    *,
    actor: Any,
    workspace: Workspace,
    monitor: Monitor,
) -> None:
    require_workspace_permission(actor, workspace, Capability.MANAGE_MONITORS)
    locked_monitor = Monitor.objects.select_for_update().get(
        pk=monitor.pk,
        workspace=workspace,
    )
    locked_monitor.delete()


@transaction.atomic
def activate_ready_monitors(*, actor: Any, workspace: Workspace) -> int:
    """Activate every ready cron monitor that can enter the active state."""
    require_workspace_permission(actor, workspace, Capability.MANAGE_MONITORS)
    monitors = Monitor.objects.select_for_update().filter(
        workspace=workspace,
        ready=True,
        schedule_mode=Monitor.ScheduleMode.CRON,
        status__in=(Monitor.Status.DRAFT, Monitor.Status.PAUSED),
    )
    activated = 0
    for monitor in monitors:
        monitor.next_check_at = _next_activation_time(monitor)
        monitor.status = (
            Monitor.Status.ACTIVE
            if monitor.next_check_at is not None
            else Monitor.Status.COMPLETED
        )
        monitor.full_clean()
        monitor.save(update_fields=("status", "next_check_at", "updated_at"))
        if monitor.status == Monitor.Status.ACTIVE:
            activated += 1
    return activated


@transaction.atomic
def pause_workspace_monitors(*, actor: Any, workspace: Workspace) -> int:
    """Pause all active cron schedules, including URLs just marked not ready."""
    require_workspace_permission(actor, workspace, Capability.MANAGE_MONITORS)
    return Monitor.objects.filter(
        workspace=workspace,
        schedule_mode=Monitor.ScheduleMode.CRON,
        status=Monitor.Status.ACTIVE,
    ).update(
        status=Monitor.Status.PAUSED,
        next_check_at=None,
        updated_at=timezone.now(),
    )


@transaction.atomic
def enqueue_ready_monitor_checks(*, actor: Any, workspace: Workspace) -> int:
    """Queue one manual check for every ready, non-completed URL."""
    require_workspace_permission(actor, workspace, Capability.MANAGE_MONITORS)

    from monitoring.tasks import enqueue_monitor_check

    monitors = workspace.monitors.filter(ready=True).exclude(
        status=Monitor.Status.COMPLETED
    )
    queued = 0
    for monitor in monitors:
        request_id = uuid4()
        enqueue_monitor_check(
            monitor_id=monitor.pk,
            scheduled_for=timezone.now(),
            execution_mode="manual",
            idempotency_key=f"monitor-check:{monitor.pk}:manual:{request_id}",
        )
        queued += 1
    return queued


def delete_expired_monitor_checks(*, now=None) -> int:
    """Delete one bounded batch of old check history, preserving active evidence."""
    from incidents.models import Incident
    from monitoring.models import MonitorCheck

    retention_days = settings.MONITOR_CHECK_RETENTION_DAYS
    batch_size = settings.MONITOR_CHECK_CLEANUP_BATCH_SIZE
    if retention_days < 1 or batch_size < 1:
        raise ValueError("Monitor-check retention settings must be positive.")

    cutoff = (now or timezone.now()) - timedelta(days=retention_days)
    active_trigger_checks = Incident.objects.filter(
        closed_at__isnull=True,
        trigger_check__isnull=False,
    ).values("trigger_check_id")
    check_ids = list(
        MonitorCheck.objects.filter(created_at__lt=cutoff)
        .exclude(pk__in=active_trigger_checks)
        .order_by("created_at", "pk")
        .values_list("pk", flat=True)[:batch_size]
    )
    if not check_ids:
        return 0
    _, deleted_by_model = MonitorCheck.objects.filter(pk__in=check_ids).delete()
    return deleted_by_model.get(MonitorCheck._meta.label, 0)
