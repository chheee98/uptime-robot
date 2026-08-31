from datetime import timedelta

import pytest
import httpx
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.utils import DatabaseError
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone

from monitoring.admin import MonitorAdmin, MonitorAdminForm
from monitoring.models import Monitor, MonitorCheck
from monitoring.services import (
    activate_ready_monitors,
    create_monitor,
    delete_expired_monitor_checks,
    enqueue_ready_monitor_checks,
    pause_workspace_monitors,
)
from monitoring.tasks import (
    HttpCheckOutcome,
    dispatch_due_checks,
    enqueue_monitor_check,
    perform_http_check,
    run_monitor_check,
)
from tenancy.admin import MonitorInline, WorkspaceAdmin
from tenancy.models import Workspace, WorkspaceMembership
from tenancy.services import create_workspace


@pytest.fixture
def monitor_users(db):
    user_model = get_user_model()
    return {
        role: user_model.objects.create_user(
            username=f"monitor-{role}",
            password="test-password",
        )
        for role in ("owner", "member", "viewer", "outsider")
    }


@pytest.fixture
def monitor_workspace(monitor_users):
    workspace = create_workspace(
        creator=monitor_users["owner"],
        name="Monitoring workspace",
        slug="monitoring-workspace",
        timezone="Asia/Phnom_Penh",
        default_cron_expression="*/7 * * * *",
        default_request_timeout_seconds=11,
        default_failure_threshold=4,
    )
    WorkspaceMembership.objects.create(
        workspace=workspace,
        user=monitor_users["member"],
        role=WorkspaceMembership.Role.MEMBER,
    )
    WorkspaceMembership.objects.create(
        workspace=workspace,
        user=monitor_users["viewer"],
        role=WorkspaceMembership.Role.VIEWER,
    )
    return workspace


@pytest.fixture
def cron_monitor(monitor_users, monitor_workspace):
    return create_monitor(
        actor=monitor_users["owner"],
        workspace=monitor_workspace,
        name="Public API",
        url="https://example.com/health",
        schedule_mode=Monitor.ScheduleMode.CRON,
        cron_expression="",
        starts_at=None,
        ends_at=None,
        max_checks=None,
        timeout_seconds=None,
        failure_threshold=None,
        expected_status_min=200,
        expected_status_max=399,
    )


@pytest.mark.django_db
def test_monitor_uses_workspace_defaults_and_allows_overrides(
    monitor_users,
    monitor_workspace,
):
    inherited = create_monitor(
        actor=monitor_users["member"],
        workspace=monitor_workspace,
        name="Inherited",
        url="https://example.com/inherited",
        schedule_mode=Monitor.ScheduleMode.CRON,
        cron_expression="",
    )
    overridden = create_monitor(
        actor=monitor_users["owner"],
        workspace=monitor_workspace,
        name="Overridden",
        url="https://example.com/overridden",
        schedule_mode=Monitor.ScheduleMode.CRON,
        cron_expression="*/2 * * * *",
        timeout_seconds=5,
        failure_threshold=2,
    )

    assert inherited.effective_cron_expression == "*/7 * * * *"
    assert inherited.effective_timeout_seconds == 11
    assert inherited.effective_failure_threshold == 4
    assert overridden.effective_cron_expression == "*/2 * * * *"
    assert overridden.effective_timeout_seconds == 5
    assert overridden.effective_failure_threshold == 2


@pytest.mark.django_db
@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.com/status",
        "https://user:secret@example.com/status",
        "http://localhost/status",
        "http://127.0.0.1/status",
        "http://169.254.169.254/latest/meta-data",
        "http://metadata.google.internal/computeMetadata/v1/",
    ],
)
def test_monitor_rejects_unsafe_urls(settings, monitor_workspace, url):
    settings.MONITOR_ALLOW_LOOPBACK_TARGETS = False
    monitor = Monitor(
        workspace=monitor_workspace,
        name="Unsafe",
        url=url,
        schedule_mode=Monitor.ScheduleMode.MANUAL,
    )

    with pytest.raises(ValidationError):
        monitor.full_clean()


@pytest.mark.django_db
def test_monitor_allows_loopback_url_when_development_setting_is_enabled(
    settings,
    monitor_workspace,
):
    settings.MONITOR_ALLOW_LOOPBACK_TARGETS = True
    monitor = Monitor(
        workspace=monitor_workspace,
        name="Local development service",
        url="http://localhost:60800/admin/",
        schedule_mode=Monitor.ScheduleMode.MANUAL,
    )

    monitor.full_clean()


@pytest.mark.django_db
def test_monitor_rejects_invalid_status_and_schedule_configuration(
    monitor_workspace,
):
    monitor = Monitor(
        workspace=monitor_workspace,
        name="Invalid",
        url="https://example.com/status",
        schedule_mode=Monitor.ScheduleMode.CRON,
        cron_expression="not a cron",
        expected_status_min=500,
        expected_status_max=200,
        starts_at=timezone.now(),
        ends_at=timezone.now() - timedelta(hours=1),
    )

    with pytest.raises(ValidationError) as exc_info:
        monitor.full_clean()

    assert "cron_expression" in exc_info.value.message_dict
    assert "expected_status_max" in exc_info.value.message_dict
    assert "ends_at" in exc_info.value.message_dict


@pytest.mark.django_db
def test_cron_monitor_can_inherit_workspace_expression(monitor_workspace):
    monitor = Monitor(
        workspace=monitor_workspace,
        name="Missing cron",
        url="https://example.com/status",
        schedule_mode=Monitor.ScheduleMode.CRON,
        cron_expression="",
    )

    monitor.full_clean()
    assert monitor.effective_cron_expression == "*/7 * * * *"


@pytest.mark.django_db
@pytest.mark.parametrize("role", ["owner", "member"])
def test_owner_and_member_can_create_monitors(
    client,
    monitor_users,
    monitor_workspace,
    role,
):
    client.force_login(monitor_users[role])

    response = client.post(
        reverse(
            "monitoring:create",
            kwargs={"workspace_slug": monitor_workspace.slug},
        ),
        {
            "ready": "on",
            "name": f"Created by {role}",
            "url": "https://example.com/health",
            "schedule_mode": Monitor.ScheduleMode.CRON,
            "cron_expression": "",
            "starts_at": "",
            "ends_at": "",
            "max_checks": "",
            "timeout_seconds": "",
            "failure_threshold": "",
            "expected_status_min": 200,
            "expected_status_max": 399,
        },
    )

    assert response.status_code == 302
    monitor = monitor_workspace.monitors.get(name=f"Created by {role}")
    assert monitor.status == Monitor.Status.DRAFT
    assert monitor.effective_cron_expression == "*/7 * * * *"


@pytest.mark.django_db
def test_viewer_has_read_only_monitor_access(
    client,
    monitor_users,
    monitor_workspace,
    cron_monitor,
):
    client.force_login(monitor_users["viewer"])

    list_response = client.get(
        reverse("monitoring:list", kwargs={"workspace_slug": monitor_workspace.slug})
    )
    detail_response = client.get(
        reverse(
            "monitoring:detail",
            kwargs={
                "workspace_slug": monitor_workspace.slug,
                "monitor_id": cron_monitor.pk,
            },
        )
    )
    create_response = client.post(
        reverse("monitoring:create", kwargs={"workspace_slug": monitor_workspace.slug}),
        {},
    )
    activate_response = client.post(
        reverse(
            "monitoring:workspace-activate",
            kwargs={"workspace_slug": monitor_workspace.slug},
        )
    )

    assert list_response.status_code == 200
    assert detail_response.status_code == 200
    assert create_response.status_code == 403
    assert activate_response.status_code == 403


@pytest.mark.django_db
def test_ui_allows_multiple_monitors_in_one_workspace(
    client,
    monitor_users,
    monitor_workspace,
    cron_monitor,
):
    client.force_login(monitor_users["owner"])

    response = client.post(
        reverse(
            "monitoring:create",
            kwargs={"workspace_slug": monitor_workspace.slug},
        ),
        {
            "ready": "on",
            "name": "Second URL",
            "url": "https://example.org/second",
            "schedule_mode": Monitor.ScheduleMode.MANUAL,
            "cron_expression": "",
            "starts_at": "",
            "ends_at": "",
            "max_checks": "",
            "timeout_seconds": "",
            "failure_threshold": "",
            "expected_status_min": 200,
            "expected_status_max": 399,
        },
    )

    assert response.status_code == 302
    assert monitor_workspace.monitors.count() == 2


@pytest.mark.django_db
def test_cross_workspace_monitor_identifier_returns_404(
    client,
    monitor_users,
    monitor_workspace,
):
    other_workspace = create_workspace(
        creator=monitor_users["outsider"],
        name="Other workspace",
        slug="other-monitoring-workspace",
    )
    other_monitor = create_monitor(
        actor=monitor_users["outsider"],
        workspace=other_workspace,
        name="Private monitor",
        url="https://example.net/health",
        schedule_mode=Monitor.ScheduleMode.MANUAL,
    )
    client.force_login(monitor_users["owner"])

    response = client.get(
        reverse(
            "monitoring:detail",
            kwargs={
                "workspace_slug": monitor_workspace.slug,
                "monitor_id": other_monitor.pk,
            },
        )
    )

    assert response.status_code == 404


@pytest.mark.django_db
def test_workspace_actions_apply_only_to_ready_monitors(
    monkeypatch,
    monitor_users,
    monitor_workspace,
    cron_monitor,
):
    unready_cron = create_monitor(
        actor=monitor_users["owner"],
        workspace=monitor_workspace,
        ready=False,
        name="Disabled URL",
        url="https://example.org/disabled",
        schedule_mode=Monitor.ScheduleMode.CRON,
    )
    ready_manual = create_monitor(
        actor=monitor_users["owner"],
        workspace=monitor_workspace,
        ready=True,
        name="Manual URL",
        url="https://example.org/manual",
        schedule_mode=Monitor.ScheduleMode.MANUAL,
    )

    activated = activate_ready_monitors(
        actor=monitor_users["member"],
        workspace=monitor_workspace,
    )
    cron_monitor.refresh_from_db()
    unready_cron.refresh_from_db()
    assert activated == 1
    assert cron_monitor.status == Monitor.Status.ACTIVE
    assert unready_cron.status == Monitor.Status.DRAFT

    enqueues = []
    monkeypatch.setattr(
        "monitoring.tasks.enqueue_monitor_check",
        lambda **kwargs: enqueues.append(kwargs),
    )
    queued = enqueue_ready_monitor_checks(
        actor=monitor_users["owner"],
        workspace=monitor_workspace,
    )
    assert queued == 2
    assert {item["monitor_id"] for item in enqueues} == {
        cron_monitor.pk,
        ready_manual.pk,
    }

    unready_cron.status = Monitor.Status.ACTIVE
    unready_cron.next_check_at = timezone.now()
    unready_cron.save(update_fields=("status", "next_check_at"))
    paused = pause_workspace_monitors(
        actor=monitor_users["member"],
        workspace=monitor_workspace,
    )
    assert paused == 2
    assert not monitor_workspace.monitors.filter(status=Monitor.Status.ACTIVE).exists()


@pytest.mark.django_db
def test_expired_cron_monitor_completes_instead_of_activating(
    monitor_users,
    monitor_workspace,
):
    monitor = create_monitor(
        actor=monitor_users["owner"],
        workspace=monitor_workspace,
        name="Expired",
        url="https://example.com/expired",
        schedule_mode=Monitor.ScheduleMode.CRON,
        ends_at=timezone.now() - timedelta(minutes=1),
    )

    activated = activate_ready_monitors(
        actor=monitor_users["owner"],
        workspace=monitor_workspace,
    )
    monitor.refresh_from_db()

    assert activated == 0
    assert monitor.status == Monitor.Status.COMPLETED
    assert monitor.next_check_at is None


@pytest.mark.django_db
def test_monitor_check_history_renders_and_slot_is_unique(
    client,
    monitor_users,
    monitor_workspace,
    cron_monitor,
):
    checked_at = timezone.now()
    MonitorCheck.objects.create(
        workspace=monitor_workspace,
        monitor=cron_monitor,
        execution_mode=MonitorCheck.ExecutionMode.MANUAL,
        scheduled_for=checked_at,
        checked_at=checked_at,
        success=True,
        status_code=204,
        latency_ms=42,
    )
    with pytest.raises(IntegrityError), transaction.atomic():
        MonitorCheck.objects.create(
            workspace=monitor_workspace,
            monitor=cron_monitor,
            execution_mode=MonitorCheck.ExecutionMode.SCHEDULED,
            scheduled_for=checked_at,
            checked_at=checked_at,
            success=True,
        )
    client.force_login(monitor_users["viewer"])

    response = client.get(
        reverse(
            "monitoring:detail",
            kwargs={
                "workspace_slug": monitor_workspace.slug,
                "monitor_id": cron_monitor.pk,
            },
        )
    )

    assert response.status_code == 200
    assert "204" in response.content.decode()
    assert "42 ms" in response.content.decode()


@pytest.mark.django_db
def test_monitor_check_retention_is_bounded_and_preserves_active_incident_evidence(
    settings,
    cron_monitor,
    monitor_workspace,
):
    from incidents.models import Incident

    settings.MONITOR_CHECK_RETENTION_DAYS = 30
    settings.MONITOR_CHECK_CLEANUP_BATCH_SIZE = 1
    now = timezone.now()
    checks = []
    for offset in (40, 39, 1):
        checked_at = now - timedelta(days=offset)
        check = MonitorCheck.objects.create(
            workspace=monitor_workspace,
            monitor=cron_monitor,
            execution_mode=MonitorCheck.ExecutionMode.SCHEDULED,
            scheduled_for=checked_at,
            checked_at=checked_at,
            success=False,
            failure_reason="retention test",
        )
        MonitorCheck.objects.filter(pk=check.pk).update(created_at=checked_at)
        checks.append(check)
    Incident.objects.create(
        workspace=monitor_workspace,
        monitor=cron_monitor,
        trigger_check=checks[0],
        opened_at=checks[0].checked_at,
        failure_summary="retention test",
    )

    deleted = delete_expired_monitor_checks(now=now)

    assert deleted == 1
    assert MonitorCheck.objects.filter(pk=checks[0].pk).exists()
    assert not MonitorCheck.objects.filter(pk=checks[1].pk).exists()
    assert MonitorCheck.objects.filter(pk=checks[2].pk).exists()


@pytest.mark.django_db
def test_dashboard_summary_is_workspace_scoped(
    client,
    monitor_users,
    monitor_workspace,
    cron_monitor,
):
    cron_monitor.health = Monitor.Health.UP
    cron_monitor.status = Monitor.Status.ACTIVE
    cron_monitor.save(update_fields=("health", "status"))
    down_monitor = create_monitor(
        actor=monitor_users["owner"],
        workspace=monitor_workspace,
        name="Down service",
        url="https://example.com/down",
        schedule_mode=Monitor.ScheduleMode.MANUAL,
    )
    down_monitor.health = Monitor.Health.DOWN
    down_monitor.save(update_fields=("health",))
    client.force_login(monitor_users["viewer"])

    response = client.get(
        reverse(
            "tenancy:dashboard",
            kwargs={"workspace_slug": monitor_workspace.slug},
        )
    )

    assert response.status_code == 200
    assert response.context["monitor_summary"] == {
        "total": 2,
        "ready_urls": 2,
        "up": 1,
        "down": 1,
        "active": 1,
    }


@pytest.mark.django_db
def test_monitor_admin_queryset_is_workspace_scoped(
    monitor_users,
    monitor_workspace,
    cron_monitor,
):
    other_workspace = create_workspace(
        creator=monitor_users["outsider"],
        name="Other workspace",
        slug="other-admin-workspace",
    )
    create_monitor(
        actor=monitor_users["outsider"],
        workspace=other_workspace,
        name="Hidden monitor",
        url="https://example.net/hidden",
        schedule_mode=Monitor.ScheduleMode.MANUAL,
    )
    request = RequestFactory().get("/admin/monitoring/monitor/")
    request.user = monitor_users["viewer"]
    model_admin = MonitorAdmin(Monitor, admin.site)

    assert list(model_admin.get_queryset(request)) == [cron_monitor]


def test_monitor_admin_form_includes_workspace():
    assert MonitorAdminForm._meta.fields[0] == "workspace"


def test_workspace_admin_embeds_monitors_and_hides_duplicate_monitor_menu():
    assert WorkspaceAdmin.inlines[0] is MonitorInline
    assert MonitorInline.max_num is None
    request = RequestFactory().get("/admin/")
    request.user = get_user_model()(is_active=True, is_staff=True, is_superuser=True)
    model_admin = MonitorAdmin(Monitor, admin.site)
    assert model_admin.get_model_perms(request) == {}
    assert not model_admin.has_add_permission(request)


@pytest.mark.django_db
def test_workspace_admin_form_shows_workspace_monitoring_actions(
    client,
    monitor_users,
    monitor_workspace,
):
    owner = monitor_users["owner"]
    owner.is_staff = True
    owner.is_superuser = True
    owner.save(update_fields=("is_staff", "is_superuser"))
    client.force_login(owner)

    response = client.get(
        reverse("admin:tenancy_workspace_change", args=(monitor_workspace.pk,))
    )
    content = response.content.decode()

    assert response.status_code == 200
    assert "Run all ready URLs now" in content
    assert "Activate ready schedules" in content
    assert "Pause workspace schedules" in content
    assert response.context["can_operate_workspace_monitoring"] is True
    assert 'name="_run_ready" disabled' not in content


@pytest.mark.django_db
def test_workspace_admin_disables_monitoring_actions_for_nonmember_superuser(
    client,
    monitor_users,
    monitor_workspace,
):
    outsider = monitor_users["outsider"]
    outsider.is_staff = True
    outsider.is_superuser = True
    outsider.save(update_fields=("is_staff", "is_superuser"))
    client.force_login(outsider)

    response = client.get(
        reverse("admin:tenancy_workspace_change", args=(monitor_workspace.pk,))
    )
    content = response.content.decode()

    assert response.status_code == 200
    assert response.context["can_operate_workspace_monitoring"] is False
    assert 'name="_run_ready" value="Run all ready URLs now" disabled' in content
    assert 'name="_activate_ready" value="Activate ready schedules" disabled' in content
    assert 'name="_pause_workspace" value="Pause workspace schedules" disabled' in content
    assert "you must be an Owner or Member" in content


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("post_key", "service_name"),
    [
        ("_run_ready", "enqueue_ready_monitor_checks"),
        ("_activate_ready", "activate_ready_monitors"),
        ("_pause_workspace", "pause_workspace_monitors"),
    ],
)
def test_workspace_admin_submit_actions_call_workspace_services(
    monkeypatch,
    monitor_users,
    monitor_workspace,
    post_key,
    service_name,
):
    request = RequestFactory().post(
        f"/admin/tenancy/workspace/{monitor_workspace.pk}/change/",
        {post_key: "1"},
    )
    request.user = monitor_users["owner"]
    calls = []
    monkeypatch.setattr(
        f"tenancy.admin.{service_name}",
        lambda **kwargs: calls.append(kwargs) or 1,
    )
    model_admin = WorkspaceAdmin(Workspace, admin.site)
    monkeypatch.setattr(model_admin, "message_user", lambda *args, **kwargs: None)

    response = model_admin.response_change(request, monitor_workspace)

    assert response.status_code == 302
    assert response.url == request.path
    assert calls == [
        {"actor": monitor_users["owner"], "workspace": monitor_workspace}
    ]


@pytest.mark.django_db
def test_dispatcher_advances_from_slot_and_does_not_dispatch_it_twice(
    monkeypatch,
    cron_monitor,
):
    slot = timezone.now().replace(minute=14, second=0, microsecond=0)
    now = slot + timedelta(minutes=1)
    cron_monitor.status = Monitor.Status.ACTIVE
    cron_monitor.next_check_at = slot
    cron_monitor.save(update_fields=("status", "next_check_at"))
    enqueues = []
    monkeypatch.setattr("monitoring.tasks.timezone.now", lambda: now)
    monkeypatch.setattr(
        "monitoring.tasks.enqueue_monitor_check",
        lambda **kwargs: enqueues.append(kwargs),
    )

    assert dispatch_due_checks.func() == 1
    assert dispatch_due_checks.func() == 0

    cron_monitor.refresh_from_db()
    assert cron_monitor.next_check_at == slot + timedelta(minutes=7)
    assert len(enqueues) == 1
    assert enqueues[0]["scheduled_for"] == slot
    assert enqueues[0]["idempotency_key"].startswith(
        f"monitor-check:{cron_monitor.pk}:scheduled:"
    )


@pytest.mark.django_db
def test_dispatcher_skips_missed_slots_and_resumes_from_now(
    monkeypatch,
    cron_monitor,
):
    now = timezone.now().replace(second=30, microsecond=0)
    stale_slot = now - timedelta(hours=10)
    cron_monitor.cron_expression = "* * * * *"
    cron_monitor.status = Monitor.Status.ACTIVE
    cron_monitor.next_check_at = stale_slot
    cron_monitor.save(
        update_fields=("cron_expression", "status", "next_check_at")
    )
    enqueues = []
    monkeypatch.setattr("monitoring.tasks.timezone.now", lambda: now)
    monkeypatch.setattr(
        "monitoring.tasks.enqueue_monitor_check",
        lambda **kwargs: enqueues.append(kwargs),
    )

    assert dispatch_due_checks.func() == 1
    assert dispatch_due_checks.func() == 0

    cron_monitor.refresh_from_db()
    assert cron_monitor.next_check_at == now.replace(second=0) + timedelta(minutes=1)
    assert cron_monitor.completed_checks == 0
    assert len(enqueues) == 1
    assert enqueues[0]["scheduled_for"] == now
    assert stale_slot not in {item["scheduled_for"] for item in enqueues}


@pytest.mark.django_db
def test_dispatcher_skips_monitor_not_marked_ready(monkeypatch, cron_monitor):
    now = timezone.now().replace(microsecond=0)
    cron_monitor.ready = False
    cron_monitor.status = Monitor.Status.ACTIVE
    cron_monitor.next_check_at = now
    cron_monitor.save(update_fields=("ready", "status", "next_check_at"))
    enqueues = []
    monkeypatch.setattr("monitoring.tasks.timezone.now", lambda: now)
    monkeypatch.setattr(
        "monitoring.tasks.enqueue_monitor_check",
        lambda **kwargs: enqueues.append(kwargs),
    )

    assert dispatch_due_checks.func() == 0
    assert enqueues == []


@pytest.mark.django_db
def test_worker_discards_stale_scheduled_task_without_recording_outcome(
    monkeypatch,
    cron_monitor,
):
    now = timezone.now().replace(microsecond=0)
    stale_slot = now - timedelta(hours=10)
    cron_monitor.status = Monitor.Status.ACTIVE
    cron_monitor.next_check_at = now + timedelta(minutes=1)
    cron_monitor.consecutive_failures = 2
    cron_monitor.save(
        update_fields=("status", "next_check_at", "consecutive_failures")
    )
    monkeypatch.setattr("monitoring.tasks.timezone.now", lambda: now)

    def unexpected_http_check(_monitor):
        raise AssertionError("A stale scheduled task must not contact the URL.")

    monkeypatch.setattr(
        "monitoring.tasks.perform_http_check",
        unexpected_http_check,
    )

    assert (
        run_monitor_check.func(
            cron_monitor.pk,
            stale_slot.isoformat(),
            MonitorCheck.ExecutionMode.SCHEDULED,
        )
        is None
    )

    cron_monitor.refresh_from_db()
    assert cron_monitor.checks.count() == 0
    assert cron_monitor.completed_checks == 0
    assert cron_monitor.consecutive_failures == 2


@pytest.mark.django_db
def test_stale_final_count_task_resumes_without_consuming_check(
    monkeypatch,
    cron_monitor,
):
    now = timezone.now().replace(microsecond=0)
    stale_slot = now - timedelta(hours=10)
    cron_monitor.status = Monitor.Status.COMPLETED
    cron_monitor.next_check_at = None
    cron_monitor.max_checks = 1
    cron_monitor.completed_checks = 0
    cron_monitor.save(
        update_fields=(
            "status",
            "next_check_at",
            "max_checks",
            "completed_checks",
        )
    )
    monkeypatch.setattr("monitoring.tasks.timezone.now", lambda: now)

    assert (
        run_monitor_check.func(
            cron_monitor.pk,
            stale_slot.isoformat(),
            MonitorCheck.ExecutionMode.SCHEDULED,
        )
        is None
    )

    cron_monitor.refresh_from_db()
    assert cron_monitor.status == Monitor.Status.ACTIVE
    assert cron_monitor.next_check_at == now
    assert cron_monitor.completed_checks == 0
    assert cron_monitor.checks.count() == 0


@pytest.mark.django_db
def test_worker_does_not_apply_stale_policy_to_manual_checks(
    monkeypatch,
    cron_monitor,
):
    now = timezone.now().replace(microsecond=0)
    old_request_time = now - timedelta(hours=10)
    monkeypatch.setattr("monitoring.tasks.timezone.now", lambda: now)
    monkeypatch.setattr(
        "monitoring.tasks.perform_http_check",
        lambda monitor: HttpCheckOutcome(True, 200, 4),
    )

    check_id = run_monitor_check.func(
        cron_monitor.pk,
        old_request_time.isoformat(),
        MonitorCheck.ExecutionMode.MANUAL,
    )

    check = MonitorCheck.objects.get(pk=check_id)
    cron_monitor.refresh_from_db()
    assert check.execution_mode == MonitorCheck.ExecutionMode.MANUAL
    assert cron_monitor.completed_checks == 0


@pytest.mark.django_db
def test_check_replay_is_idempotent_and_success_resets_failures(
    monkeypatch,
    cron_monitor,
):
    first_slot = timezone.now().replace(microsecond=0)
    monkeypatch.setattr(
        "monitoring.tasks.perform_http_check",
        lambda monitor: HttpCheckOutcome(False, 503, 12, "HTTP 503"),
    )

    first_check_id = run_monitor_check.func(
        cron_monitor.pk,
        first_slot.isoformat(),
        MonitorCheck.ExecutionMode.SCHEDULED,
    )
    replayed_check_id = run_monitor_check.func(
        cron_monitor.pk,
        first_slot.isoformat(),
        MonitorCheck.ExecutionMode.SCHEDULED,
    )

    cron_monitor.refresh_from_db()
    assert replayed_check_id == first_check_id
    assert cron_monitor.checks.count() == 1
    assert cron_monitor.completed_checks == 1
    assert cron_monitor.consecutive_failures == 1
    assert cron_monitor.health == Monitor.Health.DOWN

    monkeypatch.setattr(
        "monitoring.tasks.perform_http_check",
        lambda monitor: HttpCheckOutcome(True, 204, 8),
    )
    run_monitor_check.func(
        cron_monitor.pk,
        (first_slot + timedelta(minutes=7)).isoformat(),
        MonitorCheck.ExecutionMode.SCHEDULED,
    )

    cron_monitor.refresh_from_db()
    assert cron_monitor.checks.count() == 2
    assert cron_monitor.completed_checks == 2
    assert cron_monitor.consecutive_failures == 0
    assert cron_monitor.health == Monitor.Health.UP


@pytest.mark.django_db
def test_http_error_response_is_a_monitor_failure(monkeypatch, cron_monitor):
    real_client = httpx.Client

    def handler(request):
        return httpx.Response(503, request=request)

    monkeypatch.setattr(
        "monitoring.tasks.httpx.Client",
        lambda **kwargs: real_client(
            transport=httpx.MockTransport(handler),
            **kwargs,
        ),
    )

    outcome = perform_http_check(cron_monitor)

    assert not outcome.success
    assert outcome.status_code == 503
    assert "outside the expected range" in outcome.failure_reason


@pytest.mark.django_db
def test_transport_error_is_a_monitor_failure(monkeypatch, cron_monitor):
    real_client = httpx.Client

    def handler(request):
        raise httpx.ConnectTimeout("endpoint timed out", request=request)

    monkeypatch.setattr(
        "monitoring.tasks.httpx.Client",
        lambda **kwargs: real_client(
            transport=httpx.MockTransport(handler),
            **kwargs,
        ),
    )

    outcome = perform_http_check(cron_monitor)

    assert not outcome.success
    assert outcome.status_code is None
    assert "ConnectTimeout" in outcome.failure_reason


@pytest.mark.django_db
def test_database_failure_retries_without_recording_endpoint_failure(
    monkeypatch,
    cron_monitor,
):
    slot = timezone.now().replace(microsecond=0)
    monkeypatch.setattr(
        "monitoring.tasks.perform_http_check",
        lambda monitor: HttpCheckOutcome(True, 200, 5),
    )

    def fail_create(*args, **kwargs):
        raise DatabaseError("temporary database failure")

    monkeypatch.setattr(MonitorCheck.objects, "create", fail_create)
    with pytest.raises(DatabaseError):
        run_monitor_check.func(
            cron_monitor.pk,
            slot.isoformat(),
            MonitorCheck.ExecutionMode.MANUAL,
        )

    cron_monitor.refresh_from_db()
    assert cron_monitor.checks.count() == 0
    assert cron_monitor.health == Monitor.Health.UNKNOWN
    assert cron_monitor.consecutive_failures == 0


@pytest.mark.django_db
def test_run_now_is_available_to_member_but_not_viewer(
    client,
    monkeypatch,
    monitor_users,
    monitor_workspace,
    cron_monitor,
):
    queued = []
    monkeypatch.setattr(
        "monitoring.views.enqueue_ready_monitor_checks",
        lambda **kwargs: queued.append(kwargs) or "monitoring:test-task",
    )
    url = reverse(
        "monitoring:workspace-run-now",
        kwargs={"workspace_slug": monitor_workspace.slug},
    )

    client.force_login(monitor_users["viewer"])
    assert client.post(url).status_code == 403
    client.force_login(monitor_users["member"])
    assert client.post(url).status_code == 302
    assert len(queued) == 1


@pytest.mark.django_db
def test_completed_monitor_cannot_run_now(
    client,
    monitor_users,
    monitor_workspace,
    cron_monitor,
):
    cron_monitor.status = Monitor.Status.COMPLETED
    cron_monitor.save(update_fields=("status",))
    client.force_login(monitor_users["owner"])

    response = client.post(
        reverse(
            "monitoring:workspace-run-now",
            kwargs={"workspace_slug": monitor_workspace.slug},
        )
    )

    assert response.status_code == 302
    assert cron_monitor.checks.count() == 0


@pytest.mark.django_db
def test_dispatcher_completes_monitor_after_end_without_enqueuing(
    monkeypatch,
    cron_monitor,
):
    now = timezone.now().replace(microsecond=0)
    cron_monitor.status = Monitor.Status.ACTIVE
    cron_monitor.next_check_at = now - timedelta(minutes=7)
    cron_monitor.ends_at = now - timedelta(minutes=1)
    cron_monitor.save(update_fields=("status", "next_check_at", "ends_at"))
    enqueues = []
    monkeypatch.setattr("monitoring.tasks.timezone.now", lambda: now)
    monkeypatch.setattr(
        "monitoring.tasks.enqueue_monitor_check",
        lambda **kwargs: enqueues.append(kwargs),
    )

    assert dispatch_due_checks.func() == 0
    cron_monitor.refresh_from_db()
    assert cron_monitor.status == Monitor.Status.COMPLETED
    assert cron_monitor.next_check_at is None
    assert enqueues == []


@pytest.mark.django_db(transaction=True)
def test_manual_check_executes_through_absurd_once(
    dj_absurd,
    monkeypatch,
    monitor_users,
    monitor_workspace,
    cron_monitor,
):
    monkeypatch.setattr(
        "monitoring.tasks.perform_http_check",
        lambda monitor: HttpCheckOutcome(True, 200, 6),
    )

    queued = enqueue_ready_monitor_checks(
        actor=monitor_users["owner"],
        workspace=monitor_workspace,
    )
    runs = dj_absurd.drain(queue="monitoring")

    assert queued == 1
    assert [run.state for run in runs] == ["completed"]
    cron_monitor.refresh_from_db()
    assert cron_monitor.checks.count() == 1
    assert cron_monitor.completed_checks == 0
    assert cron_monitor.health == Monitor.Health.UP


@pytest.mark.django_db(transaction=True)
def test_absurd_idempotency_collapses_duplicate_scheduled_enqueues(
    dj_absurd,
    cron_monitor,
):
    slot = timezone.now().replace(microsecond=0)
    key = f"test-monitor-check:{cron_monitor.pk}:{slot.isoformat()}"

    first = enqueue_monitor_check(
        monitor_id=cron_monitor.pk,
        scheduled_for=slot,
        execution_mode=MonitorCheck.ExecutionMode.SCHEDULED,
        idempotency_key=key,
    )
    second = enqueue_monitor_check(
        monitor_id=cron_monitor.pk,
        scheduled_for=slot,
        execution_mode=MonitorCheck.ExecutionMode.SCHEDULED,
        idempotency_key=key,
    )

    assert first.id == second.id
