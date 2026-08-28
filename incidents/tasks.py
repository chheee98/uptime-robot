from django.tasks import task
from django_absurd import absurd_params, get_absurd_context

from incidents.services import (
    acknowledgment_event_name,
    close_recovered_incident,
    enqueue_notification_work,
    prepare_notification_channels,
    recovery_event_name,
    verify_acknowledgment,
)


RETRY_STRATEGY = {
    "kind": "exponential",
    "base_seconds": 2,
    "factor": 2,
    "max_seconds": 300,
}


def enqueue_incident_workflow(incident_id: int):
    return absurd_params(
        idempotency_key=f"incident-workflow:{incident_id}",
    ).bind(incident_workflow_v1).enqueue(incident_id=incident_id)


@task(queue_name="incidents")
@absurd_params(max_attempts=10, retry_strategy=RETRY_STRATEGY)
def incident_workflow_v1(incident_id: int) -> int:
    """Stable v1 workflow: notify, wait for ack, wait for recovery, close."""
    context = get_absurd_context()

    opening_channels = context.step(
        "prepare-opening-notification-deliveries",
        lambda: prepare_notification_channels(incident_id),
    )
    context.step(
        "enqueue-opening-email-tasks",
        lambda: enqueue_notification_work(
            incident_id,
            "opened",
            opening_channels,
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
    return incident_id


def _close_and_prepare_recovery(incident_id: int) -> list[int]:
    close_recovered_incident(incident_id)
    return prepare_notification_channels(incident_id)
