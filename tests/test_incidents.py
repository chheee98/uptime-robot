from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone
from django_absurd.models import Checkpoint

from incidents.models import Incident
from incidents.services import (
    acknowledge_incident,
    open_incident_if_threshold_reached,
    recover_active_incident,
)
from incidents.tasks import enqueue_incident_workflow
from monitoring.models import Monitor, MonitorCheck
from monitoring.services import create_monitor
from monitoring.tasks import HttpCheckOutcome, run_monitor_check
from tenancy.models import WorkspaceMembership
from tenancy.services import create_workspace


pytestmark = pytest.mark.django_db(transaction=True)


def build_domain():
    user_model = get_user_model()
    users = {
        role: user_model.objects.create_user(
            username=f"incident-{role}",
            password="test-password",
        )
        for role in ("owner", "member", "viewer", "outsider")
    }
    workspace = create_workspace(
        creator=users["owner"],
        name="Incident workspace",
        slug="incident-workspace",
        default_failure_threshold=2,
    )
    WorkspaceMembership.objects.create(
        workspace=workspace,
        user=users["member"],
        role=WorkspaceMembership.Role.MEMBER,
    )
    WorkspaceMembership.objects.create(
        workspace=workspace,
        user=users["viewer"],
        role=WorkspaceMembership.Role.VIEWER,
    )
    monitor = create_monitor(
        actor=users["owner"],
        workspace=workspace,
        name="Incident API",
        url="https://example.com/incident-health",
        schedule_mode=Monitor.ScheduleMode.MANUAL,
    )
    return users, workspace, monitor


def create_check(
    monitor: Monitor,
    *,
    success: bool,
    offset_seconds: int = 0,
) -> MonitorCheck:
    checked_at = timezone.now() + timedelta(seconds=offset_seconds)
    return MonitorCheck.objects.create(
        workspace=monitor.workspace,
        monitor=monitor,
        execution_mode=MonitorCheck.ExecutionMode.MANUAL,
        scheduled_for=checked_at,
        checked_at=checked_at,
        success=success,
        status_code=200 if success else 503,
        failure_reason="" if success else "HTTP 503",
    )


def create_open_incident(monitor: Monitor) -> Incident:
    check = create_check(monitor, success=False)
    return Incident.objects.create(
        workspace=monitor.workspace,
        monitor=monitor,
        trigger_check=check,
        opened_at=check.checked_at,
        failure_summary="HTTP 503",
    )


def test_threshold_failures_open_exactly_one_active_incident(monkeypatch):
    _, _, monitor = build_domain()
    monkeypatch.setattr(
        "incidents.tasks.enqueue_incident_workflow",
        lambda incident_id: SimpleNamespace(id=f"incidents:workflow-{incident_id}"),
    )
    monkeypatch.setattr(
        "monitoring.tasks.perform_http_check",
        lambda selected: HttpCheckOutcome(False, 503, 8, "HTTP 503"),
    )
    first_slot = timezone.now().replace(microsecond=0)

    run_monitor_check.func(monitor.pk, first_slot.isoformat(), "manual")
    assert Incident.objects.count() == 0

    run_monitor_check.func(
        monitor.pk,
        (first_slot + timedelta(seconds=1)).isoformat(),
        "manual",
    )
    run_monitor_check.func(
        monitor.pk,
        (first_slot + timedelta(seconds=2)).isoformat(),
        "manual",
    )

    incident = Incident.objects.get()
    assert incident.trigger_check.success is False
    assert incident.workflow_task_id == f"incidents:workflow-{incident.pk}"
    assert Incident.objects.filter(recovered_at__isnull=True).count() == 1


def test_database_constraint_allows_only_one_unrecovered_incident_per_monitor():
    _, _, monitor = build_domain()
    create_open_incident(monitor)

    with pytest.raises(IntegrityError), transaction.atomic():
        Incident.objects.create(
            workspace=monitor.workspace,
            monitor=monitor,
            failure_summary="Another failure",
        )


def test_recovery_before_ack_allows_a_later_outage(monkeypatch):
    _, _, monitor = build_domain()
    first_incident = create_open_incident(monitor)
    emitted = []
    monkeypatch.setattr(
        "incidents.services.emit_event",
        lambda *args, **kwargs: emitted.append((args, kwargs)),
    )

    recovery_check = create_check(monitor, success=True, offset_seconds=1)
    recover_active_incident(monitor=monitor, check=recovery_check)
    first_incident.refresh_from_db()
    assert first_incident.state == Incident.State.RECOVERED_AWAITING_ACKNOWLEDGMENT
    assert len(emitted) == 1

    monitor.consecutive_failures = monitor.effective_failure_threshold
    monitor.save(update_fields=("consecutive_failures",))
    failure_check = create_check(monitor, success=False, offset_seconds=2)
    monkeypatch.setattr(
        "incidents.tasks.enqueue_incident_workflow",
        lambda incident_id: SimpleNamespace(id=f"incidents:workflow-{incident_id}"),
    )
    second_incident = open_incident_if_threshold_reached(
        monitor=monitor,
        check=failure_check,
    )

    assert second_incident is not None
    assert second_incident.pk != first_incident.pk
    assert Incident.objects.filter(recovered_at__isnull=True).count() == 1


def test_acknowledgment_endpoint_enforces_role_and_tenant_scope(client, monkeypatch):
    users, workspace, monitor = build_domain()
    incident = create_open_incident(monitor)
    emitted = []
    monkeypatch.setattr(
        "incidents.services.emit_event",
        lambda *args, **kwargs: emitted.append((args, kwargs)),
    )
    url = reverse(
        "incidents:acknowledge",
        kwargs={"workspace_slug": workspace.slug, "incident_id": incident.pk},
    )

    client.force_login(users["viewer"])
    assert client.post(url).status_code == 403
    incident.refresh_from_db()
    assert incident.acknowledged_at is None
    assert emitted == []

    other_workspace = create_workspace(
        creator=users["outsider"],
        name="Other incident workspace",
        slug="other-incident-workspace",
    )
    other_monitor = create_monitor(
        actor=users["outsider"],
        workspace=other_workspace,
        name="Private URL",
        url="https://example.net/private-health",
        schedule_mode=Monitor.ScheduleMode.MANUAL,
    )
    other_incident = create_open_incident(other_monitor)
    cross_tenant_url = reverse(
        "incidents:acknowledge",
        kwargs={
            "workspace_slug": workspace.slug,
            "incident_id": other_incident.pk,
        },
    )
    client.force_login(users["member"])
    assert client.post(cross_tenant_url).status_code == 404
    assert client.post(url).status_code == 302

    incident.refresh_from_db()
    assert incident.acknowledged_by == users["member"]
    assert len(emitted) == 1


def test_acknowledgment_service_rejects_viewer_without_emitting(monkeypatch):
    users, workspace, monitor = build_domain()
    incident = create_open_incident(monitor)
    emitted = []
    monkeypatch.setattr(
        "incidents.services.emit_event",
        lambda *args, **kwargs: emitted.append((args, kwargs)),
    )

    with pytest.raises(PermissionDenied):
        acknowledge_incident(
            actor=users["viewer"],
            workspace=workspace,
            incident=incident,
        )

    assert emitted == []


def test_incident_pages_are_visible_to_viewers_and_workspace_scoped(client):
    users, workspace, monitor = build_domain()
    incident = create_open_incident(monitor)
    client.force_login(users["viewer"])

    list_response = client.get(
        reverse("incidents:list", kwargs={"workspace_slug": workspace.slug})
    )
    detail_response = client.get(
        reverse(
            "incidents:detail",
            kwargs={"workspace_slug": workspace.slug, "incident_id": incident.pk},
        )
    )

    assert list_response.status_code == 200
    assert detail_response.status_code == 200
    assert "Acknowledge incident" not in detail_response.content.decode()


def test_incident_workflow_enqueue_is_idempotent(dj_absurd):
    _, _, monitor = build_domain()
    incident = create_open_incident(monitor)

    first = enqueue_incident_workflow(incident.pk)
    second = enqueue_incident_workflow(incident.pk)

    assert second.id == first.id
    snapshot = dj_absurd.get_result(first.id)
    assert snapshot.task_name == "incidents.tasks.incident_workflow_v1"


def test_workflow_waits_for_ack_then_recovery_and_closes(dj_absurd, monkeypatch):
    users, workspace, monitor = build_domain()
    incident = create_open_incident(monitor)
    result = enqueue_incident_workflow(incident.pk)
    incident.workflow_task_id = result.id
    incident.save(update_fields=("workflow_task_id",))

    first_runs = dj_absurd.drain(queue="incidents")
    assert first_runs[-1].state == "sleeping"

    monkeypatch.setattr(
        "monitoring.tasks.perform_http_check",
        lambda selected: HttpCheckOutcome(False, 503, 5, "HTTP 503"),
    )
    monitor.consecutive_failures = monitor.effective_failure_threshold
    monitor.save(update_fields=("consecutive_failures",))
    slot = timezone.now().replace(microsecond=0)
    run_monitor_check.func(monitor.pk, slot.isoformat(), "manual")
    assert monitor.checks.count() == 2
    assert Incident.objects.count() == 1

    acknowledge_incident(
        actor=users["member"],
        workspace=workspace,
        incident=incident,
    )
    acknowledged_runs = dj_absurd.drain(queue="incidents")
    assert acknowledged_runs[-1].state == "sleeping"

    monitor.refresh_from_db()
    recovery_check = create_check(monitor, success=True, offset_seconds=1)
    recover_active_incident(monitor=monitor, check=recovery_check)
    recovery_runs = dj_absurd.drain(queue="incidents")
    assert recovery_runs[-1].state == "completed"

    incident.refresh_from_db()
    assert incident.state == Incident.State.CLOSED
    assert incident.closed_at is not None
    task_id = result.id.split(":", 1)[1]
    checkpoint_names = set(
        Checkpoint.objects.filter(queue="incidents", task_id=task_id).values_list(
            "checkpoint_name",
            flat=True,
        )
    )
    assert {
        "prepare-opening-notification-deliveries",
        "enqueue-opening-email-tasks",
        "wait-for-acknowledgment",
        "verify-acknowledgment",
        "wait-for-recovery",
        "close-incident-and-prepare-recovery-notification-deliveries",
        "enqueue-recovery-email-tasks",
    } <= checkpoint_names


def test_recovery_event_before_ack_is_retained_by_workflow(dj_absurd):
    users, workspace, monitor = build_domain()
    incident = create_open_incident(monitor)
    enqueue_incident_workflow(incident.pk)
    assert dj_absurd.drain(queue="incidents")[-1].state == "sleeping"

    recovery_check = create_check(monitor, success=True, offset_seconds=1)
    recover_active_incident(monitor=monitor, check=recovery_check)
    incident.refresh_from_db()
    assert incident.state == Incident.State.RECOVERED_AWAITING_ACKNOWLEDGMENT

    acknowledge_incident(
        actor=users["owner"],
        workspace=workspace,
        incident=incident,
    )
    assert dj_absurd.drain(queue="incidents")[-1].state == "completed"
    incident.refresh_from_db()
    assert incident.state == Incident.State.CLOSED


def test_recovered_incident_auto_closes_after_workspace_deadline(dj_absurd):
    _, workspace, monitor = build_domain()
    workspace.incident_auto_close_minutes = 5
    workspace.save(update_fields=("incident_auto_close_minutes",))

    with dj_absurd.freeze_time() as frozen_time:
        incident = create_open_incident(monitor)
        result = enqueue_incident_workflow(incident.pk)
        incident.workflow_task_id = result.id
        incident.save(update_fields=("workflow_task_id",))
        assert dj_absurd.drain(queue="incidents")[-1].state == "sleeping"

        recovery_check = create_check(monitor, success=True, offset_seconds=1)
        recover_active_incident(monitor=monitor, check=recovery_check)
        recovery_runs = dj_absurd.drain(queue="incidents")
        assert any(run.state == "sleeping" for run in recovery_runs)

        incident.refresh_from_db()
        assert incident.state == Incident.State.RECOVERED_AWAITING_ACKNOWLEDGMENT
        assert incident.auto_close_due_at == recovery_check.checked_at + timedelta(
            minutes=5
        )
        assert incident.auto_close_task_id

        frozen_time.shift(timedelta(minutes=5, seconds=1))
        completed_runs = dj_absurd.drain(queue="incidents")

    assert any(
        run.task_name == "incidents.tasks.auto_close_recovered_incident"
        and run.state == "completed"
        for run in completed_runs
    )
    incident.refresh_from_db()
    assert incident.state == Incident.State.CLOSED
    assert incident.auto_closed_at is not None
    assert incident.closed_at == incident.auto_closed_at
    assert incident.acknowledged_at is None
    assert incident.acknowledged_by_id is None
    assert dj_absurd.get_result(result.id).state == "completed"


def test_manual_acknowledgment_before_deadline_prevents_automatic_close(dj_absurd):
    users, workspace, monitor = build_domain()
    workspace.incident_auto_close_minutes = 5
    workspace.save(update_fields=("incident_auto_close_minutes",))

    with dj_absurd.freeze_time() as frozen_time:
        incident = create_open_incident(monitor)
        enqueue_incident_workflow(incident.pk)
        dj_absurd.drain(queue="incidents")
        recovery_check = create_check(monitor, success=True, offset_seconds=1)
        recover_active_incident(monitor=monitor, check=recovery_check)
        acknowledge_incident(
            actor=users["owner"],
            workspace=workspace,
            incident=incident,
        )
        dj_absurd.drain(queue="incidents")

        frozen_time.shift(timedelta(minutes=5, seconds=1))
        dj_absurd.drain(queue="incidents")

    incident.refresh_from_db()
    assert incident.state == Incident.State.CLOSED
    assert incident.acknowledged_by == users["owner"]
    assert incident.auto_closed_at is None
