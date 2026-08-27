from datetime import timedelta

import pytest
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone

from monitoring.admin import MonitorAdmin, MonitorAdminForm
from monitoring.models import Monitor, MonitorCheck
from monitoring.services import create_monitor, pause_monitor, resume_monitor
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
def test_monitor_rejects_unsafe_urls(monitor_workspace, url):
    monitor = Monitor(
        workspace=monitor_workspace,
        name="Unsafe",
        url=url,
        schedule_mode=Monitor.ScheduleMode.MANUAL,
    )

    with pytest.raises(ValidationError):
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
    resume_response = client.post(
        reverse(
            "monitoring:resume",
            kwargs={
                "workspace_slug": monitor_workspace.slug,
                "monitor_id": cron_monitor.pk,
            },
        )
    )

    assert list_response.status_code == 200
    assert detail_response.status_code == 200
    assert create_response.status_code == 403
    assert resume_response.status_code == 403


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
def test_member_can_activate_pause_and_resume_cron_monitor(
    monitor_users,
    monitor_workspace,
    cron_monitor,
):
    activated = resume_monitor(
        actor=monitor_users["member"],
        workspace=monitor_workspace,
        monitor=cron_monitor,
    )
    assert activated.status == Monitor.Status.ACTIVE
    assert activated.next_check_at is not None

    paused = pause_monitor(
        actor=monitor_users["member"],
        workspace=monitor_workspace,
        monitor=activated,
    )
    assert paused.status == Monitor.Status.PAUSED
    assert paused.next_check_at is None

    resumed = resume_monitor(
        actor=monitor_users["member"],
        workspace=monitor_workspace,
        monitor=paused,
    )
    assert resumed.status == Monitor.Status.ACTIVE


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

    completed = resume_monitor(
        actor=monitor_users["owner"],
        workspace=monitor_workspace,
        monitor=monitor,
    )

    assert completed.status == Monitor.Status.COMPLETED
    assert completed.next_check_at is None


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
