from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.contrib import admin
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from incidents.models import Incident, NotificationDelivery
from incidents.services import (
    acknowledge_incident,
    prepare_notification_deliveries,
    recover_active_incident,
)
from incidents.tasks import send_notification_email
from tenancy.models import EmailNotificationChannel
from tests.test_incidents import build_domain, create_check, create_open_incident


pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def use_memory_mailer(settings):
    settings.MAILERS = {
        "default": {
            "BACKEND": "django.core.mail.backends.locmem.EmailBackend",
        }
    }
    mail.outbox = []


def add_channel(workspace, *, enabled=True, suffix="operations"):
    return EmailNotificationChannel.objects.create(
        workspace=workspace,
        name=suffix.title(),
        recipient=f"{suffix}@example.test",
        enabled=enabled,
    )


def test_workflow_sends_opening_and_recovery_email_once(dj_absurd):
    users, workspace, monitor = build_domain()
    workspace.timezone = "Asia/Phnom_Penh"
    workspace.save(update_fields=("timezone",))
    enabled_channel = add_channel(workspace)
    add_channel(workspace, enabled=False, suffix="disabled")
    create_check(monitor, success=False, offset_seconds=-120)
    incident = create_open_incident(monitor)

    from incidents.tasks import enqueue_incident_workflow

    enqueue_incident_workflow(incident.pk)
    first_runs = dj_absurd.drain(queue="incidents")

    assert any(run.state == "sleeping" for run in first_runs)
    opening = NotificationDelivery.objects.get(
        incident=incident,
        message_kind=NotificationDelivery.MessageKind.OPENED,
    )
    assert opening.channel_id_snapshot == enabled_channel.pk
    assert opening.state == NotificationDelivery.State.SENT
    assert opening.attempt_count == 1
    assert opening.sent_at is not None
    assert NotificationDelivery.objects.count() == 1
    assert len(mail.outbox) == 1
    assert mail.outbox[0].subject == "[DOWN] Incident workspace: Incident API"
    assert "+07:00" in mail.outbox[0].body
    assert opening.message_id == mail.outbox[0].extra_headers["Message-ID"]
    assert len(mail.outbox[0].alternatives) == 1
    assert mail.outbox[0].alternatives[0].mimetype == "text/html"

    recovery_check = create_check(monitor, success=True, offset_seconds=60)
    recover_active_incident(monitor=monitor, check=recovery_check)
    recovery_runs = dj_absurd.drain(queue="incidents")

    assert any(run.state == "completed" for run in recovery_runs)
    incident.refresh_from_db()
    assert incident.state == Incident.State.RECOVERED_AWAITING_ACKNOWLEDGMENT
    recovery = NotificationDelivery.objects.get(
        incident=incident,
        message_kind=NotificationDelivery.MessageKind.RECOVERED,
    )
    assert recovery.state == NotificationDelivery.State.SENT
    assert NotificationDelivery.objects.count() == 2
    assert len(mail.outbox) == 2
    assert mail.outbox[1].subject == (
        "[RECOVERED] Incident workspace: Incident API"
    )
    assert "down for approximately 3 minutes" in mail.outbox[1].body
    assert "Incident opened (failure threshold reached):" in mail.outbox[1].body
    assert "Initial failure: HTTP 503" in mail.outbox[1].body

    acknowledge_incident(
        actor=users["owner"],
        workspace=workspace,
        incident=incident,
    )
    final_runs = dj_absurd.drain(queue="incidents")

    assert any(run.state == "completed" for run in final_runs)
    incident.refresh_from_db()
    assert incident.state == Incident.State.CLOSED
    assert NotificationDelivery.objects.count() == 2
    assert len(mail.outbox) == 2


def test_recovery_and_delivery_enqueue_are_transactional(monkeypatch):
    _, workspace, monitor = build_domain()
    add_channel(workspace)
    incident = create_open_incident(monitor)
    recovery_check = create_check(monitor, success=True, offset_seconds=1)
    emitted = []
    monkeypatch.setattr(
        "incidents.tasks.enqueue_notification_email",
        lambda delivery_id: (_ for _ in ()).throw(RuntimeError("queue unavailable")),
    )
    monkeypatch.setattr(
        "incidents.services.emit_event",
        lambda *args, **kwargs: emitted.append((args, kwargs)),
    )

    with pytest.raises(RuntimeError, match="queue unavailable"):
        recover_active_incident(monitor=monitor, check=recovery_check)

    incident.refresh_from_db()
    assert incident.recovered_at is None
    assert NotificationDelivery.objects.count() == 0
    assert emitted == []


def test_delivery_creation_and_enqueue_are_transactional(monkeypatch):
    _, workspace, monitor = build_domain()
    add_channel(workspace)
    incident = create_open_incident(monitor)
    monkeypatch.setattr(
        "incidents.tasks.enqueue_notification_email",
        lambda delivery_id: (_ for _ in ()).throw(RuntimeError("queue unavailable")),
    )

    with pytest.raises(RuntimeError, match="queue unavailable"):
        prepare_notification_deliveries(
            incident.pk,
            NotificationDelivery.MessageKind.OPENED,
        )

    assert NotificationDelivery.objects.count() == 0


def test_delivery_preparation_replay_does_not_duplicate_rows_or_tasks(dj_absurd):
    _, workspace, monitor = build_domain()
    add_channel(workspace)
    incident = create_open_incident(monitor)

    first_ids = prepare_notification_deliveries(
        incident.pk,
        NotificationDelivery.MessageKind.OPENED,
    )
    first_task_id = NotificationDelivery.objects.get().task_id
    second_ids = prepare_notification_deliveries(
        incident.pk,
        NotificationDelivery.MessageKind.OPENED,
    )

    assert second_ids == first_ids
    assert NotificationDelivery.objects.count() == 1
    assert NotificationDelivery.objects.get().task_id == first_task_id
    assert dj_absurd.get_result(first_task_id).task_name == (
        "incidents.tasks.send_notification_email"
    )
    dj_absurd.drain(queue="incidents")
    assert len(mail.outbox) == 1


def test_already_sent_delivery_task_returns_without_sending(dj_absurd):
    _, workspace, monitor = build_domain()
    add_channel(workspace)
    incident = create_open_incident(monitor)
    (delivery_id,) = prepare_notification_deliveries(
        incident.pk,
        NotificationDelivery.MessageKind.OPENED,
    )
    delivery = NotificationDelivery.objects.get(pk=delivery_id)
    delivery.state = NotificationDelivery.State.SENT
    delivery.sent_at = timezone.now()
    delivery.save(update_fields=("state", "sent_at"))

    runs = dj_absurd.drain(queue="incidents")

    assert runs[-1].state == "completed"
    delivery.refresh_from_db()
    assert delivery.attempt_count == 0
    assert mail.outbox == []


def test_transient_email_failure_retries_then_marks_delivery_sent(
    dj_absurd,
    monkeypatch,
):
    _, workspace, monitor = build_domain()
    add_channel(workspace)
    incident = create_open_incident(monitor)
    calls = []

    def flaky_send(delivery):
        calls.append(delivery.pk)
        if len(calls) == 1:
            raise ConnectionError("temporary SMTP outage")
        return 1

    monkeypatch.setattr("incidents.tasks.send_delivery_message", flaky_send)

    with dj_absurd.freeze_time() as frozen_time:
        (delivery_id,) = prepare_notification_deliveries(
            incident.pk,
            NotificationDelivery.MessageKind.OPENED,
        )
        first_runs = dj_absurd.drain(queue="incidents")
        delivery = NotificationDelivery.objects.get(pk=delivery_id)
        assert first_runs[-1].state == "failed"
        assert delivery.state == NotificationDelivery.State.RETRYING
        assert delivery.attempt_count == 1
        assert "temporary SMTP outage" in delivery.last_error

        frozen_time.shift(timedelta(seconds=2))
        second_runs = dj_absurd.drain(queue="incidents")

    delivery.refresh_from_db()
    assert second_runs[-1].state == "completed"
    assert delivery.state == NotificationDelivery.State.SENT
    assert delivery.attempt_count == 2
    assert delivery.sent_at is not None
    assert delivery.last_error == ""
    assert len(calls) == 2


def test_incident_detail_and_admin_expose_delivery_history(client):
    users, workspace, monitor = build_domain()
    channel = add_channel(workspace)
    incident = create_open_incident(monitor)
    delivery = NotificationDelivery.objects.create(
        workspace=workspace,
        incident=incident,
        channel=channel,
        channel_id_snapshot=channel.pk,
        channel_name=channel.name,
        recipient=channel.recipient,
        message_kind=NotificationDelivery.MessageKind.OPENED,
        message_id=f"<test-delivery-{incident.pk}@example.test>",
        state=NotificationDelivery.State.RETRYING,
        attempt_count=2,
        last_error="ConnectionError: SMTP unavailable",
    )
    client.force_login(users["viewer"])

    response = client.get(
        reverse(
            "incidents:detail",
            kwargs={"workspace_slug": workspace.slug, "incident_id": incident.pk},
        )
    )

    content = response.content.decode()
    assert response.status_code == 200
    assert delivery.recipient in content
    assert "Retrying" in content
    assert "SMTP unavailable" in content
    assert NotificationDelivery in admin.site._registry


def test_direct_already_sent_task_call_is_idempotent(monkeypatch):
    _, workspace, monitor = build_domain()
    channel = add_channel(workspace)
    incident = create_open_incident(monitor)
    delivery = NotificationDelivery.objects.create(
        workspace=workspace,
        incident=incident,
        channel=channel,
        channel_id_snapshot=channel.pk,
        channel_name=channel.name,
        recipient=channel.recipient,
        message_kind=NotificationDelivery.MessageKind.OPENED,
        message_id=f"<sent-delivery-{incident.pk}@example.test>",
        state=NotificationDelivery.State.SENT,
        sent_at=timezone.now(),
    )
    calls = []
    monkeypatch.setattr(
        "incidents.tasks.send_delivery_message",
        lambda selected: calls.append(selected),
    )

    result = send_notification_email.func(SimpleNamespace(attempt=2), delivery.pk)

    assert result == delivery.pk
    assert calls == []
