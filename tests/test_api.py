import json
from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIClient

from incidents.models import Incident, NotificationDelivery
from monitoring.models import Monitor, MonitorCheck
from monitoring.services import create_monitor
from tenancy.models import EmailNotificationChannel, WorkspaceMembership
from tenancy.services import create_workspace


@pytest.fixture
def api_users(db):
    user_model = get_user_model()
    return {
        role: user_model.objects.create_user(
            username=f"api-{role}",
            email=f"api-{role}@example.test",
            password="test-password",
        )
        for role in ("owner", "second-owner", "member", "viewer", "outsider")
    }


@pytest.fixture
def api_workspace(api_users):
    workspace = create_workspace(
        creator=api_users["owner"],
        name="API workspace",
        slug="api-workspace",
        timezone="Asia/Phnom_Penh",
        default_cron_expression="*/5 * * * *",
        default_request_timeout_seconds=10,
        default_failure_threshold=2,
    )
    WorkspaceMembership.objects.create(
        workspace=workspace,
        user=api_users["member"],
        role=WorkspaceMembership.Role.MEMBER,
    )
    WorkspaceMembership.objects.create(
        workspace=workspace,
        user=api_users["viewer"],
        role=WorkspaceMembership.Role.VIEWER,
    )
    return workspace


@pytest.fixture
def api_monitor(api_users, api_workspace):
    return create_monitor(
        actor=api_users["owner"],
        workspace=api_workspace,
        name="Public website",
        url="https://example.com/health",
        schedule_mode=Monitor.ScheduleMode.CRON,
        cron_expression="",
    )


def authenticated_client(user):
    client = APIClient()
    client.force_authenticate(user=user)
    return client


@pytest.mark.django_db
def test_workspace_api_requires_authentication():
    response = APIClient().get("/api/v1/workspaces/")

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "not_authenticated"


@pytest.mark.django_db
def test_session_api_requires_csrf_for_login_and_returns_current_user(api_users):
    client = APIClient(enforce_csrf_checks=True)

    missing_csrf = client.post(
        "/api/v1/auth/login/",
        {"username": api_users["owner"].username, "password": "test-password"},
        format="json",
    )
    assert missing_csrf.status_code == 403
    assert missing_csrf.json()["error"]["code"] == "csrf_failed"

    csrf_response = client.get("/api/v1/auth/csrf/")
    token = csrf_response.json()["csrf_token"]
    login_response = client.post(
        "/api/v1/auth/login/",
        {"username": api_users["owner"].username, "password": "test-password"},
        format="json",
        HTTP_X_CSRFTOKEN=token,
    )
    current_user = client.get("/api/v1/auth/me/")

    assert csrf_response.status_code == 200
    assert login_response.status_code == 200
    assert current_user.status_code == 200
    assert current_user.json()["username"] == api_users["owner"].username


@pytest.mark.django_db
def test_workspace_api_lists_only_memberships_and_exposes_role_capabilities(
    api_users,
    api_workspace,
):
    create_workspace(
        creator=api_users["second-owner"],
        name="Hidden workspace",
        slug="hidden-workspace",
    )
    client = authenticated_client(api_users["member"])

    response = client.get("/api/v1/workspaces/")

    assert response.status_code == 200
    assert response.json()["count"] == 1
    workspace = response.json()["results"][0]
    assert workspace["slug"] == api_workspace.slug
    assert workspace["role"] == WorkspaceMembership.Role.MEMBER
    assert "manage_monitors" in workspace["capabilities"]
    assert "manage_workspace" not in workspace["capabilities"]


@pytest.mark.django_db
def test_workspace_api_generates_slug_and_owner_can_update_settings(api_users):
    client = authenticated_client(api_users["outsider"])
    created = client.post(
        "/api/v1/workspaces/",
        {"name": "Frontend Platform", "slug": ""},
        format="json",
    )

    assert created.status_code == 201
    assert created.json()["slug"] == "frontend-platform"
    assert created.json()["role"] == WorkspaceMembership.Role.OWNER

    updated = client.patch(
        "/api/v1/workspaces/frontend-platform/",
        {"default_failure_threshold": 5},
        format="json",
    )
    assert updated.status_code == 200
    assert updated.json()["default_failure_threshold"] == 5


@pytest.mark.django_db
def test_workspace_api_rejects_viewer_mutation_and_hides_other_workspaces(
    api_users,
    api_workspace,
):
    other = create_workspace(
        creator=api_users["second-owner"],
        name="Other",
        slug="other",
    )
    client = authenticated_client(api_users["viewer"])

    forbidden = client.patch(
        f"/api/v1/workspaces/{api_workspace.slug}/",
        {"name": "Not allowed"},
        format="json",
    )
    hidden = client.get(f"/api/v1/workspaces/{other.slug}/")

    assert forbidden.status_code == 403
    assert forbidden.json()["error"]["code"] == "permission_denied"
    assert hidden.status_code == 404


@pytest.mark.django_db
def test_workspace_summary_returns_monitor_and_incident_counts(
    api_users,
    api_workspace,
    api_monitor,
):
    client = authenticated_client(api_users["viewer"])

    response = client.get(f"/api/v1/workspaces/{api_workspace.slug}/summary/")

    assert response.status_code == 200
    assert response.json()["monitors"]["total"] == 1
    assert response.json()["incidents"]["total"] == 0


@pytest.mark.django_db
def test_membership_api_preserves_final_owner_and_is_owner_only(
    api_users,
    api_workspace,
):
    owner_membership = api_workspace.memberships.get(user=api_users["owner"])
    owner_client = authenticated_client(api_users["owner"])
    viewer_client = authenticated_client(api_users["viewer"])

    viewer_list = viewer_client.get(
        f"/api/v1/workspaces/{api_workspace.slug}/members/"
    )
    demote_final_owner = owner_client.patch(
        f"/api/v1/workspaces/{api_workspace.slug}/members/{owner_membership.pk}/",
        {"role": WorkspaceMembership.Role.VIEWER},
        format="json",
    )
    added = owner_client.post(
        f"/api/v1/workspaces/{api_workspace.slug}/members/",
        {
            "username": api_users["outsider"].username,
            "role": WorkspaceMembership.Role.VIEWER,
        },
        format="json",
    )
    viewers = owner_client.get(
        f"/api/v1/workspaces/{api_workspace.slug}/members/",
        {"role": WorkspaceMembership.Role.VIEWER, "ordering": "username"},
    )

    assert viewer_list.status_code == 403
    assert demote_final_owner.status_code == 400
    assert "non_field_errors" in demote_final_owner.json()["error"]["fields"]
    assert added.status_code == 201
    assert added.json()["user"]["username"] == api_users["outsider"].username
    assert viewers.status_code == 200
    assert viewers.json()["count"] == 2


@pytest.mark.django_db
def test_email_channel_api_is_workspace_scoped_and_owner_only(
    api_users,
    api_workspace,
):
    owner_client = authenticated_client(api_users["owner"])
    member_client = authenticated_client(api_users["member"])

    forbidden = member_client.post(
        f"/api/v1/workspaces/{api_workspace.slug}/email-channels/",
        {"name": "Ops", "recipient": "ops@example.test", "enabled": True},
        format="json",
    )
    created = owner_client.post(
        f"/api/v1/workspaces/{api_workspace.slug}/email-channels/",
        {"name": "Ops", "recipient": "ops@example.test", "enabled": True},
        format="json",
    )
    channel_id = created.json()["id"]
    updated = owner_client.patch(
        f"/api/v1/workspaces/{api_workspace.slug}/email-channels/{channel_id}/",
        {"enabled": False},
        format="json",
    )
    disabled = owner_client.get(
        f"/api/v1/workspaces/{api_workspace.slug}/email-channels/",
        {"enabled": "false"},
    )

    assert forbidden.status_code == 403
    assert created.status_code == 201
    assert updated.status_code == 200
    assert updated.json()["enabled"] is False
    assert disabled.status_code == 200
    assert disabled.json()["count"] == 1


@pytest.mark.django_db
def test_monitor_api_reuses_workspace_defaults_and_role_permissions(
    api_users,
    api_workspace,
):
    viewer_client = authenticated_client(api_users["viewer"])
    member_client = authenticated_client(api_users["member"])
    payload = {
        "name": "Status page",
        "url": "https://example.com/status",
        "schedule_mode": Monitor.ScheduleMode.CRON,
        "cron_expression": "",
    }

    forbidden = viewer_client.post(
        f"/api/v1/workspaces/{api_workspace.slug}/monitors/",
        payload,
        format="json",
    )
    created = member_client.post(
        f"/api/v1/workspaces/{api_workspace.slug}/monitors/",
        payload,
        format="json",
    )

    assert forbidden.status_code == 403
    assert created.status_code == 201
    assert created.json()["effective_cron_expression"] == "*/5 * * * *"
    assert created.json()["effective_failure_threshold"] == 2


@pytest.mark.django_db
def test_monitor_api_hides_cross_workspace_ids(api_users, api_workspace):
    other = create_workspace(
        creator=api_users["second-owner"],
        name="Other monitors",
        slug="other-monitors",
    )
    foreign_monitor = create_monitor(
        actor=api_users["second-owner"],
        workspace=other,
        name="Foreign",
        url="https://example.net/",
    )
    client = authenticated_client(api_users["owner"])

    response = client.get(
        f"/api/v1/workspaces/{api_workspace.slug}/monitors/{foreign_monitor.pk}/"
    )

    assert response.status_code == 404


@pytest.mark.django_db
def test_monitor_check_history_is_paginated(api_users, api_workspace, api_monitor):
    now = timezone.now()
    for sequence in range(2):
        MonitorCheck.objects.create(
            workspace=api_workspace,
            monitor=api_monitor,
            execution_mode=MonitorCheck.ExecutionMode.MANUAL,
            scheduled_for=now + timedelta(seconds=sequence),
            checked_at=now + timedelta(seconds=sequence),
            success=sequence == 0,
            status_code=200 if sequence == 0 else 503,
            failure_reason="" if sequence == 0 else "HTTP 503",
        )
    client = authenticated_client(api_users["viewer"])

    response = client.get(
        f"/api/v1/workspaces/{api_workspace.slug}/monitors/{api_monitor.pk}/checks/"
    )

    assert response.status_code == 200
    assert response.json()["count"] == 2
    assert {item["outcome"] for item in response.json()["results"]} == {"up", "down"}


@pytest.mark.django_db
def test_workspace_monitoring_actions_use_ready_service_and_permissions(
    monkeypatch,
    api_users,
    api_workspace,
):
    calls = []

    def fake_run(*, actor, workspace):
        calls.append((actor.pk, workspace.pk))
        return 3

    monkeypatch.setattr(
        "monitoring.api.views.enqueue_ready_monitor_checks",
        fake_run,
    )
    member_client = authenticated_client(api_users["member"])
    viewer_client = authenticated_client(api_users["viewer"])
    url = f"/api/v1/workspaces/{api_workspace.slug}/monitoring/run-now/"

    queued = member_client.post(url, {}, format="json")
    forbidden = viewer_client.post(url, {}, format="json")

    assert queued.status_code == 202
    assert queued.json() == {"affected_count": 3}
    assert calls == [(api_users["member"].pk, api_workspace.pk)]
    assert forbidden.status_code == 403


@pytest.mark.django_db
def test_session_workspace_mutations_require_csrf(
    monkeypatch,
    api_users,
    api_workspace,
):
    monkeypatch.setattr(
        "monitoring.api.views.enqueue_ready_monitor_checks",
        lambda **kwargs: 1,
    )
    client = APIClient(enforce_csrf_checks=True)
    client.force_login(api_users["member"])
    url = f"/api/v1/workspaces/{api_workspace.slug}/monitoring/run-now/"

    missing_csrf = client.post(url, {}, format="json")
    token = client.get("/api/v1/auth/csrf/").json()["csrf_token"]
    accepted = client.post(url, {}, format="json", HTTP_X_CSRFTOKEN=token)

    assert missing_csrf.status_code == 403
    assert missing_csrf.json()["error"]["code"] == "csrf_failed"
    assert accepted.status_code == 202


@pytest.mark.django_db
def test_incident_api_exposes_safe_delivery_history_and_authorized_acknowledgment(
    monkeypatch,
    api_users,
    api_workspace,
    api_monitor,
):
    now = timezone.now()
    check = MonitorCheck.objects.create(
        workspace=api_workspace,
        monitor=api_monitor,
        execution_mode=MonitorCheck.ExecutionMode.MANUAL,
        scheduled_for=now,
        checked_at=now,
        success=False,
        status_code=503,
        failure_reason="HTTP 503",
    )
    incident = Incident.objects.create(
        workspace=api_workspace,
        monitor=api_monitor,
        trigger_check=check,
        opened_at=now,
        failure_summary="HTTP 503",
        workflow_task_id="internal-workflow-id",
    )
    channel = EmailNotificationChannel.objects.create(
        workspace=api_workspace,
        name="Operations",
        recipient="ops@example.test",
    )
    NotificationDelivery.objects.create(
        workspace=api_workspace,
        incident=incident,
        channel=channel,
        channel_id_snapshot=channel.pk,
        channel_name=channel.name,
        recipient=channel.recipient,
        message_kind=NotificationDelivery.MessageKind.OPENED,
        message_id="internal-message-id",
        task_id="internal-task-id",
        last_error="internal SMTP diagnostic",
    )
    monkeypatch.setattr("incidents.services.emit_event", lambda *args, **kwargs: None)

    viewer_client = authenticated_client(api_users["viewer"])
    member_client = authenticated_client(api_users["member"])
    detail_url = f"/api/v1/workspaces/{api_workspace.slug}/incidents/{incident.pk}/"

    detail = viewer_client.get(detail_url)
    deliveries = viewer_client.get(
        f"{detail_url}deliveries/",
        {"message_kind": NotificationDelivery.MessageKind.OPENED},
    )
    forbidden = viewer_client.post(f"{detail_url}acknowledge/", {}, format="json")
    acknowledged = member_client.post(
        f"{detail_url}acknowledge/",
        {},
        format="json",
    )

    assert detail.status_code == 200
    assert detail.json()["state"] == Incident.State.OPEN
    assert detail.json()["can_acknowledge"] is False
    delivery = detail.json()["deliveries"][0]
    assert "message_id" not in delivery
    assert "task_id" not in delivery
    assert "last_error" not in delivery
    assert "workflow_task_id" not in detail.json()
    assert deliveries.status_code == 200
    assert deliveries.json()["count"] == 1
    assert "message_id" not in deliveries.json()["results"][0]
    assert forbidden.status_code == 403
    assert acknowledged.status_code == 200
    assert acknowledged.json()["changed"] is True
    assert acknowledged.json()["incident"]["state"] == Incident.State.ACKNOWLEDGED


@pytest.mark.django_db
def test_openapi_schema_lists_public_phase_seven_routes():
    client = APIClient()

    response = client.get("/api/v1/schema/", HTTP_ACCEPT="application/json")
    schema = json.loads(response.content)

    assert response.status_code == 200
    assert schema["openapi"] == "3.0.2"
    assert "/api/v1/workspaces/" in schema["paths"]
    assert (
        "/api/v1/workspaces/{workspace_slug}/monitors/{id}/checks/"
        in schema["paths"]
    )
    assert (
        "/api/v1/workspaces/{workspace_slug}/incidents/{id}/acknowledge/"
        in schema["paths"]
    )
    assert (
        "/api/v1/workspaces/{workspace_slug}/incidents/{id}/deliveries/"
        in schema["paths"]
    )
