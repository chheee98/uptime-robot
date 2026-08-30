import logging

from django.db import transaction
from django.tasks import task
from django.utils import timezone
from django_absurd import absurd_params, get_absurd_context

from incidents.models import Incident, NotificationDelivery
from incidents.notifications import send_delivery_message
from incidents.services import (
    acknowledgment_event_name,
    close_recovered_incident,
    close_recovered_incident_automatically,
    enqueue_notification_work,
    prepare_notification_deliveries,
    recovery_event_name,
    verify_acknowledgment,
)


RETRY_STRATEGY = {
    "kind": "exponential",
    "base_seconds": 2,
    "factor": 2,
    "max_seconds": 300,
}
EMAIL_MAX_ATTEMPTS = 5
AUTO_CLOSE_BATCH_SIZE = 100
logger = logging.getLogger(__name__)


def enqueue_incident_workflow(incident_id: int):
    return absurd_params(
        idempotency_key=f"incident-workflow:{incident_id}",
    ).bind(incident_workflow_v1).enqueue(incident_id=incident_id)


def enqueue_notification_email(delivery_id: int):
    return absurd_params(
        idempotency_key=f"notification-delivery:{delivery_id}",
    ).bind(send_notification_email).enqueue(delivery_id=delivery_id)


def enqueue_incident_auto_close(incident_id: int, due_at):
    return (
        absurd_params(idempotency_key=f"incident-auto-close:{incident_id}")
        .bind(auto_close_recovered_incident)
        .using(run_after=due_at)
        .enqueue(incident_id=incident_id)
    )


@task(queue_name="incidents", takes_context=True)
@absurd_params(max_attempts=EMAIL_MAX_ATTEMPTS, retry_strategy=RETRY_STRATEGY)
def send_notification_email(context, delivery_id: int) -> int:
    with transaction.atomic():
        delivery = (
            NotificationDelivery.objects.select_for_update(of=("self",))
            .select_related(
                "incident__monitor",
                "incident__trigger_check",
                "workspace",
            )
            .get(pk=delivery_id)
        )
        if delivery.state == NotificationDelivery.State.SENT:
            logger.info(
                "Skipped already-sent notification delivery",
                extra={
                    "queue": "incidents",
                    "workspace_id": delivery.workspace_id,
                    "monitor_id": delivery.incident.monitor_id,
                    "incident_id": delivery.incident_id,
                    "delivery_id": delivery.pk,
                },
            )
            return delivery.pk
        delivery.attempt_count = max(delivery.attempt_count + 1, context.attempt)
        delivery.last_attempt_at = timezone.now()
        delivery.state = NotificationDelivery.State.PENDING
        delivery.last_error = ""
        delivery.save(
            update_fields=(
                "attempt_count",
                "last_attempt_at",
                "state",
                "last_error",
                "updated_at",
            )
        )

    try:
        sent_count = send_delivery_message(delivery)
        if sent_count != 1:
            raise RuntimeError(f"Email backend reported {sent_count} sent messages.")
    except Exception as exc:
        with transaction.atomic():
            failed_delivery = NotificationDelivery.objects.select_for_update().get(
                pk=delivery_id
            )
            failed_delivery.state = (
                NotificationDelivery.State.FAILED
                if context.attempt >= EMAIL_MAX_ATTEMPTS
                else NotificationDelivery.State.RETRYING
            )
            failed_delivery.last_error = f"{type(exc).__name__}: {exc}"[:2000]
            failed_delivery.save(
                update_fields=("state", "last_error", "updated_at")
            )
        logger.warning(
            "Notification delivery failed",
            extra={
                "queue": "incidents",
                "workspace_id": delivery.workspace_id,
                "monitor_id": delivery.incident.monitor_id,
                "incident_id": delivery.incident_id,
                "delivery_id": delivery.pk,
                "outcome": "failed",
            },
            exc_info=True,
        )
        raise

    with transaction.atomic():
        sent_delivery = NotificationDelivery.objects.select_for_update().get(
            pk=delivery_id
        )
        if sent_delivery.state != NotificationDelivery.State.SENT:
            sent_delivery.state = NotificationDelivery.State.SENT
            sent_delivery.sent_at = timezone.now()
            sent_delivery.last_error = ""
            sent_delivery.save(
                update_fields=("state", "sent_at", "last_error", "updated_at")
            )
    logger.info(
        "Sent incident notification email",
        extra={
            "queue": "incidents",
            "workspace_id": delivery.workspace_id,
            "monitor_id": delivery.incident.monitor_id,
            "incident_id": delivery.incident_id,
            "delivery_id": delivery.pk,
            "outcome": "sent",
        },
    )
    return delivery_id


@task(queue_name="incidents")
@absurd_params(max_attempts=5, retry_strategy=RETRY_STRATEGY)
def auto_close_recovered_incident(incident_id: int) -> int:
    closed_incident_id, _ = close_recovered_incident_automatically(incident_id)
    return closed_incident_id


@task(queue_name="incidents")
@absurd_params(max_attempts=5, retry_strategy=RETRY_STRATEGY)
def close_due_recovered_incidents() -> int:
    """Reconcile overdue incidents if their dedicated delayed task was missed."""
    incident_ids = list(
        Incident.objects.filter(
            recovered_at__isnull=False,
            acknowledged_at__isnull=True,
            closed_at__isnull=True,
            auto_close_due_at__lte=timezone.now(),
        )
        .order_by("auto_close_due_at", "pk")
        .values_list("pk", flat=True)[:AUTO_CLOSE_BATCH_SIZE]
    )
    closed = 0
    for incident_id in incident_ids:
        _, changed = close_recovered_incident_automatically(incident_id)
        closed += int(changed)
    logger.info(
        "Reconciled overdue recovered incidents",
        extra={"queue": "incidents", "count": closed},
    )
    return closed


@task(queue_name="incidents")
@absurd_params(max_attempts=10, retry_strategy=RETRY_STRATEGY)
def incident_workflow_v1(incident_id: int) -> int:
    """Stable v1 workflow: notify, wait for ack, wait for recovery, close."""
    context = get_absurd_context()
    incident = Incident.objects.only("workspace_id", "monitor_id").get(pk=incident_id)
    log_context = {
        "queue": "incidents",
        "workspace_id": incident.workspace_id,
        "monitor_id": incident.monitor_id,
        "incident_id": incident_id,
        "task_id": context.absurd_ctx.task_id,
    }
    logger.info("Started or resumed incident workflow", extra=log_context)

    opening_deliveries = context.step(
        "prepare-opening-notification-deliveries",
        lambda: prepare_notification_deliveries(
            incident_id,
            NotificationDelivery.MessageKind.OPENED,
        ),
    )
    context.step(
        "enqueue-opening-email-tasks",
        lambda: enqueue_notification_work(
            incident_id,
            "opened",
            opening_deliveries,
        ),
    )

    acknowledgment_payload = context.await_event(
        acknowledgment_event_name(incident_id),
        step_name="wait-for-acknowledgment",
    )
    context.step(
        "verify-acknowledgment",
        lambda: verify_acknowledgment(incident_id, acknowledgment_payload),
    )

    context.await_event(
        recovery_event_name(incident_id),
        step_name="wait-for-recovery",
    )
    recovery_channels = context.step(
        "close-incident-and-prepare-recovery-notification-deliveries",
        lambda: _close_and_prepare_recovery(incident_id),
    )
    context.step(
        "enqueue-recovery-email-tasks",
        lambda: enqueue_notification_work(
            incident_id,
            "recovered",
            recovery_channels,
        ),
    )
    logger.info("Completed incident workflow", extra=log_context)
    return incident_id


def _close_and_prepare_recovery(incident_id: int) -> list[int]:
    close_recovered_incident(incident_id)
    return prepare_notification_deliveries(
        incident_id,
        NotificationDelivery.MessageKind.RECOVERED,
    )
