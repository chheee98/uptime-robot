from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from django.db import transaction
from django.utils import timezone
from django_absurd import emit_event

from incidents.models import Incident, NotificationDelivery
from incidents.notifications import notification_message_id
from monitoring.models import Monitor, MonitorCheck
from tenancy.models import Workspace
from tenancy.rbac import Capability, require_workspace_permission


INCIDENT_QUEUE = "incidents"
logger = logging.getLogger(__name__)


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


@transaction.atomic
def prepare_notification_deliveries(
    incident_id: int,
    message_kind: str,
) -> list[int]:
    """Create the email outbox and enqueue it atomically and idempotently."""
    if message_kind not in NotificationDelivery.MessageKind.values:
        raise ValueError(f"Unsupported notification message kind: {message_kind}")

    incident = Incident.objects.select_related("workspace").get(pk=incident_id)
    channels = incident.workspace.email_channels.filter(enabled=True).order_by("pk")
    delivery_ids = []
    for channel in channels:
        delivery, _ = NotificationDelivery.objects.get_or_create(
            incident=incident,
            channel_id_snapshot=channel.pk,
            message_kind=message_kind,
            defaults={
                "workspace_id": incident.workspace_id,
                "channel": channel,
                "channel_name": channel.name,
                "recipient": channel.recipient,
                "message_id": notification_message_id(
                    incident_id=incident.pk,
                    message_kind=message_kind,
                    channel_id=channel.pk,
                ),
            },
        )
        _ensure_delivery_task(delivery)
        delivery_ids.append(delivery.pk)
    return delivery_ids


def enqueue_notification_work(
    incident_id: int,
    message_kind: str,
    delivery_ids: list[int],
) -> int:
    """Reconfirm each checkpointed outbox enqueue using its stable task key."""
    deliveries = NotificationDelivery.objects.filter(
        pk__in=delivery_ids,
        incident_id=incident_id,
        message_kind=message_kind,
    )
    count = 0
    with transaction.atomic():
        for delivery in deliveries.select_for_update().order_by("pk"):
            _ensure_delivery_task(delivery)
            count += 1
    return count


def _ensure_delivery_task(delivery: NotificationDelivery) -> None:
    from incidents.tasks import enqueue_notification_email

    result = enqueue_notification_email(delivery.pk)
    if delivery.task_id != result.id:
        delivery.task_id = result.id
        delivery.save(update_fields=("task_id", "updated_at"))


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
    logger.info(
        "Opened incident",
        extra={
            "queue": INCIDENT_QUEUE,
            "workspace_id": incident.workspace_id,
            "monitor_id": incident.monitor_id,
            "incident_id": incident.pk,
            "check_id": check.pk,
            "task_id": result.id,
        },
    )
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
    incident.auto_close_due_at = check.checked_at + timedelta(
        minutes=incident.workspace.incident_auto_close_minutes
    )
    incident.save(
        update_fields=("recovered_at", "auto_close_due_at", "updated_at")
    )
    prepare_notification_deliveries(
        incident.pk,
        NotificationDelivery.MessageKind.RECOVERED,
    )
    from incidents.tasks import enqueue_incident_auto_close

    auto_close_result = enqueue_incident_auto_close(
        incident.pk,
        incident.auto_close_due_at,
    )
    incident.auto_close_task_id = auto_close_result.id
    incident.save(update_fields=("auto_close_task_id", "updated_at"))
    emit_event(
        recovery_event_name(incident.pk),
        {
            "incident_id": incident.pk,
            "monitor_check_id": check.pk,
            "recovered_at": check.checked_at.isoformat(),
        },
        queue=INCIDENT_QUEUE,
    )
    logger.info(
        "Recorded incident recovery",
        extra={
            "queue": INCIDENT_QUEUE,
            "workspace_id": incident.workspace_id,
            "monitor_id": incident.monitor_id,
            "incident_id": incident.pk,
            "check_id": check.pk,
        },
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
    if locked_incident.closed_at is not None:
        return locked_incident, False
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
    logger.info(
        "Acknowledged incident",
        extra={
            "queue": INCIDENT_QUEUE,
            "workspace_id": locked_incident.workspace_id,
            "monitor_id": locked_incident.monitor_id,
            "incident_id": locked_incident.pk,
        },
    )
    return locked_incident, True


def verify_acknowledgment(incident_id: int, payload: object) -> dict:
    incident = Incident.objects.get(pk=incident_id)
    if (
        isinstance(payload, dict)
        and payload.get("automatic") is True
        and payload.get("incident_id") == incident.pk
    ):
        if incident.auto_closed_at is None or incident.closed_at is None:
            raise RuntimeError(
                "Automatic-close event arrived before incident state committed."
            )
        return payload
    if incident.acknowledged_at is None or incident.acknowledged_by_id is None:
        raise RuntimeError("Acknowledgment event arrived before incident state committed.")
    if not isinstance(payload, dict) or payload.get("user_id") != incident.acknowledged_by_id:
        raise RuntimeError("Acknowledgment event does not match the incident record.")
    return payload


@transaction.atomic
def close_recovered_incident_automatically(incident_id: int) -> tuple[int, bool]:
    incident = (
        Incident.objects.select_for_update()
        .select_related("workspace")
        .get(pk=incident_id)
    )
    if incident.closed_at is not None or incident.acknowledged_at is not None:
        return incident.pk, False
    if incident.recovered_at is None or incident.auto_close_due_at is None:
        return incident.pk, False

    now = timezone.now()
    if now < incident.auto_close_due_at:
        return incident.pk, False

    incident.auto_closed_at = now
    incident.closed_at = max(now, incident.recovered_at)
    incident.save(update_fields=("auto_closed_at", "closed_at", "updated_at"))
    emit_event(
        acknowledgment_event_name(incident.pk),
        {
            "incident_id": incident.pk,
            "automatic": True,
            "closed_at": incident.closed_at.isoformat(),
        },
        queue=INCIDENT_QUEUE,
    )
    logger.info(
        "Automatically closed recovered incident",
        extra={
            "queue": INCIDENT_QUEUE,
            "workspace_id": incident.workspace_id,
            "monitor_id": incident.monitor_id,
            "incident_id": incident.pk,
        },
    )
    return incident.pk, True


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
    logger.info(
        "Closed acknowledged recovered incident",
        extra={
            "queue": INCIDENT_QUEUE,
            "workspace_id": incident.workspace_id,
            "monitor_id": incident.monitor_id,
            "incident_id": incident.pk,
        },
    )
    return incident.pk
