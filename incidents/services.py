from __future__ import annotations

from typing import Any

from django.db import transaction
from django.utils import timezone
from django_absurd import emit_event

from incidents.models import Incident
from monitoring.models import Monitor, MonitorCheck
from tenancy.models import Workspace
from tenancy.rbac import Capability, require_workspace_permission


INCIDENT_QUEUE = "incidents"


def acknowledgment_event_name(incident_id: int) -> str:
    return f"incident.ack:{incident_id}"


def recovery_event_name(incident_id: int) -> str:
    return f"incident.recovered:{incident_id}"


def _failure_summary(check: MonitorCheck) -> str:
    if check.failure_reason:
        return check.failure_reason[:500]
    if check.status_code is not None:
        return f"Unexpected HTTP status {check.status_code}."
    return "The endpoint check failed."


def prepare_notification_channels(incident_id: int) -> list[int]:
    """Checkpoint the enabled recipients selected for a future delivery step."""
    return list(
        Incident.objects.get(pk=incident_id)
        .workspace.email_channels.filter(enabled=True)
        .order_by("pk")
        .values_list("pk", flat=True)
    )


def enqueue_notification_work(
    incident_id: int,
    message_kind: str,
    channel_ids: list[int],
) -> int:
    """Phase 6 replaces this seam with idempotent email outbox enqueues."""
    del incident_id, message_kind, channel_ids
    return 0


@transaction.atomic
def open_incident_if_threshold_reached(
    *,
    monitor: Monitor,
    check: MonitorCheck,
) -> Incident | None:
    if check.success or monitor.consecutive_failures < monitor.effective_failure_threshold:
        return None

    existing = (
        Incident.objects.select_for_update()
        .filter(monitor=monitor, recovered_at__isnull=True)
        .first()
    )
    if existing is not None:
        return existing

    incident = Incident.objects.create(
        workspace_id=monitor.workspace_id,
        monitor=monitor,
        trigger_check=check,
        opened_at=check.checked_at,
        failure_summary=_failure_summary(check),
    )

    from incidents.tasks import enqueue_incident_workflow

    result = enqueue_incident_workflow(incident.pk)
    incident.workflow_task_id = result.id
    incident.save(update_fields=("workflow_task_id", "updated_at"))
    return incident


@transaction.atomic
def recover_active_incident(
    *,
    monitor: Monitor,
    check: MonitorCheck,
) -> Incident | None:
    if not check.success:
        return None

    incident = (
        Incident.objects.select_for_update()
        .filter(monitor=monitor, recovered_at__isnull=True)
        .first()
    )
    if incident is None:
        return None

    incident.recovered_at = check.checked_at
    incident.save(update_fields=("recovered_at", "updated_at"))
    emit_event(
        recovery_event_name(incident.pk),
        {
            "incident_id": incident.pk,
            "monitor_check_id": check.pk,
            "recovered_at": check.checked_at.isoformat(),
        },
        queue=INCIDENT_QUEUE,
    )
    return incident


@transaction.atomic
def acknowledge_incident(
    *,
    actor: Any,
    workspace: Workspace,
    incident: Incident,
) -> tuple[Incident, bool]:
    require_workspace_permission(
        actor,
        workspace,
        Capability.ACKNOWLEDGE_INCIDENTS,
    )
    locked_incident = Incident.objects.select_for_update().get(
        pk=incident.pk,
        workspace=workspace,
    )
    if locked_incident.acknowledged_at is not None:
        return locked_incident, False

    locked_incident.acknowledged_at = timezone.now()
    locked_incident.acknowledged_by = actor
    locked_incident.save(
        update_fields=("acknowledged_at", "acknowledged_by", "updated_at")
    )
    emit_event(
        acknowledgment_event_name(locked_incident.pk),
        {
            "incident_id": locked_incident.pk,
            "user_id": actor.pk,
            "acknowledged_at": locked_incident.acknowledged_at.isoformat(),
        },
        queue=INCIDENT_QUEUE,
    )
    return locked_incident, True


def verify_acknowledgment(incident_id: int, payload: object) -> dict:
    incident = Incident.objects.get(pk=incident_id)
    if incident.acknowledged_at is None or incident.acknowledged_by_id is None:
        raise RuntimeError("Acknowledgment event arrived before incident state committed.")
    if not isinstance(payload, dict) or payload.get("user_id") != incident.acknowledged_by_id:
        raise RuntimeError("Acknowledgment event does not match the incident record.")
    return payload


@transaction.atomic
def close_recovered_incident(incident_id: int) -> int:
    incident = Incident.objects.select_for_update().get(pk=incident_id)
    if incident.closed_at is not None:
        return incident.pk
    if incident.acknowledged_at is None or incident.recovered_at is None:
        raise RuntimeError("Incident cannot close before acknowledgment and recovery.")
    incident.closed_at = max(
        timezone.now(),
        incident.acknowledged_at,
        incident.recovered_at,
    )
    incident.save(update_fields=("closed_at", "updated_at"))
    return incident.pk
