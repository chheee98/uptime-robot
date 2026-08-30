import json
from datetime import timedelta

import pytest
from django.core.cache import cache
from django.db import connection
from django.contrib.auth import get_user_model
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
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


def configuration_payload(configuration):
    workspace_fields = (
        "name",
        "timezone",
        "default_cron_expression",
        "default_request_timeout_seconds",
        "default_failure_threshold",
        "incident_auto_close_minutes",
    )
    monitor_fields = (
        "id",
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
    )
    return {
        **{field: configuration[field] for field in workspace_fields},
        "monitors": [
            {field: monitor[field] for field in monitor_fields}
            for monitor in configuration["monitors"]
        ],
        "members": [
            {
                "id": membership["id"],
                "username": membership["username"],
                "role": membership["role"],
            }
            for membership in configuration["members"]
        ],
        "email_channels": [
            {
                "id": channel["id"],
                "name": channel["name"],
                "recipient": channel["recipient"],
                "enabled": channel["enabled"],
            }
            for channel in configuration["email_channels"]
        ],
    }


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
def test_user_autocomplete_is_authenticated_limited_and_safe(api_users):
    url = "/api/v1/users/autocomplete/"
    unauthenticated = APIClient().get(url, {"q": "api-view"})
    client = authenticated_client(api_users["owner"])
    too_short = client.get(url, {"q": "a"})
    response = client.get(url, {"q": "api-view"})

    assert unauthenticated.status_code == 403
    assert too_short.status_code == 400
    assert response.status_code == 200
    assert response.json()["count"] == 1
    result = response.json()["results"][0]
    assert result["username"] == api_users["viewer"].username
    assert set(result) == {"id", "username", "display_name"}


@pytest.mark.django_db
def test_timezone_autocomplete_returns_iana_names(api_users):
    client = authenticated_client(api_users["owner"])

    response = client.get(
        "/api/v1/workspace-options/timezones/",
        {"q": "phnom"},
    )

    assert response.status_code == 200
    assert response.json()["results"] == [
        {"value": "Asia/Phnom_Penh", "label": "Asia/Phnom_Penh"}
    ]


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
    assert workspace["summary"]["member_count"] == 3
    assert workspace["summary"]["monitors"]["total"] == 0


@pytest.mark.django_db
def test_workspace_api_creates_reads_and_updates_nested_configuration(api_users):
    client = authenticated_client(api_users["outsider"])
    created = client.post(
        "/api/v1/workspaces/",
        {
            "name": "Frontend Platform",
            "slug": "",
            "monitors": [
                {
                    "ready": True,
                    "name": "Frontend",
                    "url": "https://example.com/",
                    "schedule_mode": Monitor.ScheduleMode.CRON,
                    "cron_expression": "",
                    "starts_at": None,
                    "ends_at": None,
                    "max_checks": None,
                    "timeout_seconds": None,
                    "failure_threshold": None,
                    "expected_status_min": 200,
                    "expected_status_max": 399,
                }
            ],
            "members": [
                {
                    "username": api_users["viewer"].username,
                    "role": WorkspaceMembership.Role.VIEWER,
                }
            ],
            "email_channels": [
                {
                    "name": "Operations",
                    "recipient": "operations@example.test",
                    "enabled": True,
                }
            ],
        },
        format="json",
    )

    assert created.status_code == 201
    assert created.json()["slug"] == "frontend-platform"
    assert created.json()["role"] == WorkspaceMembership.Role.OWNER
    assert len(created.json()["monitors"]) == 1
    assert len(created.json()["members"]) == 2
    assert len(created.json()["email_channels"]) == 1
    assert created.json()["monitors"][0]["effective_failure_threshold"] == 3

    payload = configuration_payload(created.json())
    payload["default_failure_threshold"] = 5
    payload["monitors"][0]["name"] = "Primary frontend"
    payload["email_channels"][0]["enabled"] = False
    payload["members"].append(
        {
            "username": api_users["member"].username,
            "role": WorkspaceMembership.Role.MEMBER,
        }
    )
    payload["monitors"].append(
        {
            "ready": False,
            "name": "Status page",
            "url": "https://status.example.com/",
            "schedule_mode": Monitor.ScheduleMode.MANUAL,
            "cron_expression": "",
            "starts_at": None,
            "ends_at": None,
            "max_checks": None,
            "timeout_seconds": 5,
            "failure_threshold": 2,
            "expected_status_min": 200,
            "expected_status_max": 299,
        }
    )
    updated = client.put(
        "/api/v1/workspaces/frontend-platform/",
        payload,
        format="json",
    )
    retrieved = client.get("/api/v1/workspaces/frontend-platform/")
    patch_rejected = client.patch(
        "/api/v1/workspaces/frontend-platform/",
        {"name": "Partial"},
        format="json",
    )

    assert updated.status_code == 200
    assert updated.json()["default_failure_threshold"] == 5
    assert {item["name"] for item in updated.json()["monitors"]} == {
        "Primary frontend",
        "Status page",
    }
    assert len(updated.json()["members"]) == 3
    assert updated.json()["email_channels"][0]["enabled"] is False
    assert retrieved.status_code == 200
    assert retrieved.json() == updated.json()
    assert patch_rejected.status_code == 405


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

    forbidden = client.put(
        f"/api/v1/workspaces/{api_workspace.slug}/",
        {"name": "Not allowed"},
        format="json",
    )
    configuration_forbidden = client.get(
        f"/api/v1/workspaces/{api_workspace.slug}/"
    )
    hidden = client.get(f"/api/v1/workspaces/{other.slug}/")

    assert forbidden.status_code == 403
    assert forbidden.json()["error"]["code"] == "permission_denied"
    assert configuration_forbidden.status_code == 403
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
    assert response.json()["summary"]["monitors"]["total"] == 1
    assert response.json()["summary"]["incidents"]["total"] == 0


@pytest.mark.django_db
def test_membership_api_preserves_final_owner_and_is_owner_only(
    api_users,
    api_workspace,
):
    owner_client = authenticated_client(api_users["owner"])
    viewer_client = authenticated_client(api_users["viewer"])

    viewer_list = viewer_client.get(
        f"/api/v1/workspaces/{api_workspace.slug}/members/"
    )
    configuration = owner_client.get(
        f"/api/v1/workspaces/{api_workspace.slug}/"
    ).json()
    payload = configuration_payload(configuration)
    owner_row = next(
        item
        for item in payload["members"]
        if item["username"] == api_users["owner"].username
    )
    owner_row["delete"] = True
    remove_final_owner = owner_client.put(
        f"/api/v1/workspaces/{api_workspace.slug}/",
        payload,
        format="json",
    )
    direct_add = owner_client.post(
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
    assert remove_final_owner.status_code == 400
    assert "members" in remove_final_owner.json()["error"]["fields"]
    assert direct_add.status_code == 405
    assert viewers.status_code == 200
    assert viewers.json()["count"] == 1
    assert api_workspace.memberships.filter(
        user=api_users["owner"],
        role=WorkspaceMembership.Role.OWNER,
    ).exists()


@pytest.mark.django_db
def test_email_channel_api_is_workspace_scoped_and_owner_only(
    api_users,
    api_workspace,
):
    EmailNotificationChannel.objects.create(
        workspace=api_workspace,
        name="Ops",
        recipient="ops@example.test",
        enabled=False,
    )
    owner_client = authenticated_client(api_users["owner"])
    member_client = authenticated_client(api_users["member"])

    forbidden = member_client.get(
        f"/api/v1/workspaces/{api_workspace.slug}/email-channels/"
    )
    direct_create = owner_client.post(
        f"/api/v1/workspaces/{api_workspace.slug}/email-channels/",
        {"name": "Ops", "recipient": "ops@example.test", "enabled": True},
        format="json",
    )
    disabled = owner_client.get(
        f"/api/v1/workspaces/{api_workspace.slug}/email-channels/",
        {"enabled": "false"},
    )

    assert forbidden.status_code == 403
    assert direct_create.status_code == 405
    assert disabled.status_code == 200
    assert disabled.json()["count"] == 1


@pytest.mark.django_db
def test_monitor_api_is_read_only_and_exposes_effective_workspace_defaults(
    api_users,
    api_workspace,
    api_monitor,
):
    viewer_client = authenticated_client(api_users["viewer"])
    member_client = authenticated_client(api_users["member"])

    visible = viewer_client.get(
        f"/api/v1/workspaces/{api_workspace.slug}/monitors/"
    )
    direct_create = member_client.post(
        f"/api/v1/workspaces/{api_workspace.slug}/monitors/",
        {
            "name": "Status page",
            "url": "https://example.com/status",
        },
        format="json",
    )

    assert visible.status_code == 200
    assert visible.json()["results"][0]["id"] == api_monitor.pk
    assert visible.json()["results"][0]["effective_cron_expression"] == "*/5 * * * *"
    assert visible.json()["results"][0]["effective_failure_threshold"] == 2
    assert direct_create.status_code == 405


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
def test_workspace_configuration_rejects_foreign_nested_ids_atomically(
    api_users,
    api_workspace,
    api_monitor,
):
    other = create_workspace(
        creator=api_users["second-owner"],
        name="Foreign configuration",
        slug="foreign-configuration",
    )
    foreign_monitor = create_monitor(
        actor=api_users["second-owner"],
        workspace=other,
        name="Foreign",
        url="https://foreign.example.test/",
    )
    client = authenticated_client(api_users["owner"])
    detail_url = f"/api/v1/workspaces/{api_workspace.slug}/"
    payload = configuration_payload(client.get(detail_url).json())
    payload["name"] = "Must roll back"
    payload["monitors"][0]["id"] = foreign_monitor.pk

    response = client.put(detail_url, payload, format="json")

    api_workspace.refresh_from_db()
    assert response.status_code == 400
    assert "monitors" in response.json()["error"]["fields"]
    assert api_workspace.name == "API workspace"
    assert api_workspace.monitors.filter(pk=api_monitor.pk).exists()


@pytest.mark.django_db
def test_workspace_configuration_uses_explicit_nested_deletions(
    api_users,
    api_workspace,
    api_monitor,
):
    channel = EmailNotificationChannel.objects.create(
        workspace=api_workspace,
        name="Delete me",
        recipient="delete-me@example.test",
    )
    viewer_membership = api_workspace.memberships.get(user=api_users["viewer"])
    client = authenticated_client(api_users["owner"])
    detail_url = f"/api/v1/workspaces/{api_workspace.slug}/"
    payload = configuration_payload(client.get(detail_url).json())
    payload["monitors"] = [{"id": api_monitor.pk, "delete": True}]
    payload["members"] = [
        item for item in payload["members"] if item["id"] != viewer_membership.pk
    ] + [{"id": viewer_membership.pk, "delete": True}]
    payload["email_channels"] = [{"id": channel.pk, "delete": True}]

    response = client.put(detail_url, payload, format="json")

    assert response.status_code == 200
    assert response.json()["monitors"] == []
    assert len(response.json()["members"]) == 2
    assert response.json()["email_channels"] == []
    assert not Monitor.objects.filter(pk=api_monitor.pk).exists()
    assert not WorkspaceMembership.objects.filter(pk=viewer_membership.pk).exists()
    assert not EmailNotificationChannel.objects.filter(pk=channel.pk).exists()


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
    assert "/api/v1/users/autocomplete/" in schema["paths"]
    assert "/api/v1/workspace-options/timezones/" in schema["paths"]
    assert "/api/v1/workspaces/" in schema["paths"]
    assert set(schema["paths"]["/api/v1/workspaces/{slug}/"]) == {"get", "put"}
    assert set(
        schema["paths"]["/api/v1/workspaces/{workspace_slug}/monitors/"]
    ) == {"get"}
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


@pytest.mark.django_db
def test_api_page_size_is_capped(api_users, api_workspace):
    for index in range(5):
        create_monitor(
            actor=api_users["owner"],
            workspace=api_workspace,
            name=f"Monitor {index}",
            url=f"https://example.com/{index}",
        )
    client = authenticated_client(api_users["viewer"])

    with override_settings(API_PAGE_SIZE=1, API_MAX_PAGE_SIZE=2):
        response = client.get(
            f"/api/v1/workspaces/{api_workspace.slug}/monitors/",
            {"page_size": 100},
        )

    assert response.status_code == 200
    assert response.json()["count"] == 5
    assert len(response.json()["results"]) == 2


@pytest.mark.django_db
def test_api_mutations_are_throttled_but_reads_are_not(
    monkeypatch,
    api_users,
    api_workspace,
):
    monkeypatch.setattr(
        "monitoring.api.views.enqueue_ready_monitor_checks",
        lambda **kwargs: 0,
    )
    cache.clear()
    client = authenticated_client(api_users["member"])
    action_url = f"/api/v1/workspaces/{api_workspace.slug}/monitoring/run-now/"

    with override_settings(API_MUTATION_RATE="1/minute"):
        first = client.post(action_url, {}, format="json")
        throttled = client.post(action_url, {}, format="json")
        reads = [client.get("/api/v1/workspaces/") for _ in range(3)]
    cache.clear()

    assert first.status_code == 202
    assert throttled.status_code == 429
    assert throttled.json()["error"]["code"] == "throttled"
    assert all(response.status_code == 200 for response in reads)


@pytest.mark.django_db
def test_api_rejects_oversized_json_with_sanitized_error(api_users):
    client = authenticated_client(api_users["owner"])

    with override_settings(DATA_UPLOAD_MAX_MEMORY_SIZE=64):
        response = client.post(
            "/api/v1/workspaces/",
            {"name": "x" * 200},
            format="json",
        )

    assert response.status_code == 413
    assert response.json() == {
        "error": {
            "code": "request_too_large",
            "message": "The request exceeds the configured size limit.",
        }
    }


def test_api_cors_preflight_allows_only_configured_origin():
    client = APIClient()

    with override_settings(CORS_ALLOWED_ORIGINS=["https://frontend.example"]):
        allowed = client.options(
            "/api/v1/workspaces/",
            HTTP_ORIGIN="https://frontend.example",
            HTTP_ACCESS_CONTROL_REQUEST_METHOD="POST",
        )
        denied = client.options(
            "/api/v1/workspaces/",
            HTTP_ORIGIN="https://untrusted.example",
            HTTP_ACCESS_CONTROL_REQUEST_METHOD="POST",
        )

    assert allowed["access-control-allow-origin"] == "https://frontend.example"
    assert allowed["access-control-allow-credentials"] == "true"
    assert "access-control-allow-origin" not in denied


@pytest.mark.django_db
def test_unhandled_api_errors_are_sanitized(
    monkeypatch,
    api_users,
):
    from tenancy.api.views import WorkspaceViewSet

    def fail(_self):
        raise RuntimeError("secret internal diagnostic")

    monkeypatch.setattr(WorkspaceViewSet, "get_queryset", fail)
    client = authenticated_client(api_users["owner"])
    response = client.get("/api/v1/workspaces/")

    assert response.status_code == 500
    assert response.json() == {
        "error": {
            "code": "server_error",
            "message": "The request could not be completed.",
        }
    }
    assert b"secret internal diagnostic" not in response.content


@pytest.mark.django_db
def test_workspace_list_query_count_does_not_grow_with_workspace_count(api_users):
    for index in range(4):
        create_workspace(
            creator=api_users["owner"],
            name=f"Query workspace {index}",
            slug=f"query-workspace-{index}",
        )
    client = authenticated_client(api_users["owner"])

    with CaptureQueriesContext(connection) as queries:
        response = client.get("/api/v1/workspaces/")

    assert response.status_code == 200
    assert response.json()["count"] == 4
    assert len(queries) <= 4
