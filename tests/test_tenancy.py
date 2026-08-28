import pytest
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.forms import inlineformset_factory
from django.test import RequestFactory
from django.urls import reverse

from tenancy.admin import WorkspaceAdmin, WorkspaceMembershipInlineFormSet
from tenancy.forms import WorkspaceCreateForm
from tenancy.models import EmailNotificationChannel, Workspace, WorkspaceMembership
from tenancy.rbac import Capability, role_allows
from tenancy.services import (
    FinalOwnerError,
    change_membership_role,
    create_workspace,
    remove_workspace_member,
    update_workspace,
)


@pytest.fixture
def users(db):
    user_model = get_user_model()
    return {
        name: user_model.objects.create_user(username=name, password="test-password")
        for name in ("owner", "second-owner", "member", "viewer", "outsider")
    }


@pytest.fixture
def workspace(users):
    workspace = create_workspace(
        creator=users["owner"],
        name="Primary workspace",
        slug="primary",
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
    return workspace


@pytest.mark.django_db
def test_workspace_creation_atomically_assigns_creator_as_owner(users):
    workspace = create_workspace(
        creator=users["owner"],
        name="Operations",
        slug="operations",
        timezone="Asia/Phnom_Penh",
    )

    membership = WorkspaceMembership.objects.get(workspace=workspace)
    assert membership.user == users["owner"]
    assert membership.role == WorkspaceMembership.Role.OWNER
    assert workspace.default_cron_expression == "*/5 * * * *"
    assert workspace.incident_auto_close_minutes == 1440


@pytest.mark.django_db
def test_workspace_slug_is_optional_generated_unique_and_then_immutable(users):
    form = WorkspaceCreateForm(
        data={
            "name": "Customer Operations",
            "slug": "",
            "timezone": "UTC",
            "default_cron_expression": "*/5 * * * *",
            "default_request_timeout_seconds": 10,
            "default_failure_threshold": 3,
            "incident_auto_close_minutes": 1440,
        }
    )
    assert form.is_valid(), form.errors

    first = create_workspace(creator=users["owner"], **form.cleaned_data)
    second = create_workspace(
        creator=users["second-owner"],
        name="Customer Operations",
    )

    assert first.slug == "customer-operations"
    assert second.slug == "customer-operations-2"

    first.slug = "renamed-workspace"
    with pytest.raises(ValidationError, match="cannot be changed"):
        first.save()


@pytest.mark.django_db
def test_workspace_admin_allows_slug_only_during_creation(users, workspace):
    workspace_admin = WorkspaceAdmin(Workspace, admin.site)
    request = RequestFactory().get("/admin/tenancy/workspace/")
    request.user = users["owner"]

    assert "slug" not in workspace_admin.get_readonly_fields(request, None)
    assert "slug" in workspace_admin.get_readonly_fields(request, workspace)


@pytest.mark.django_db
def test_user_can_have_a_different_role_in_each_workspace(users, workspace):
    second = create_workspace(
        creator=users["member"],
        name="Secondary",
        slug="secondary",
    )
    WorkspaceMembership.objects.create(
        workspace=second,
        user=users["owner"],
        role=WorkspaceMembership.Role.VIEWER,
    )

    roles = dict(
        users["owner"].workspace_memberships.values_list("workspace__slug", "role")
    )
    assert roles == {
        "primary": WorkspaceMembership.Role.OWNER,
        "secondary": WorkspaceMembership.Role.VIEWER,
    }


def test_role_capability_matrix():
    assert all(
        role_allows(WorkspaceMembership.Role.OWNER, capability)
        for capability in Capability
    )
    assert role_allows(
        WorkspaceMembership.Role.MEMBER,
        Capability.MANAGE_MONITORS,
    )
    assert role_allows(
        WorkspaceMembership.Role.MEMBER,
        Capability.ACKNOWLEDGE_INCIDENTS,
    )
    assert not role_allows(
        WorkspaceMembership.Role.MEMBER,
        Capability.MANAGE_WORKSPACE,
    )
    assert not role_allows(
        WorkspaceMembership.Role.VIEWER,
        Capability.MANAGE_MONITORS,
    )
    assert not role_allows(
        WorkspaceMembership.Role.VIEWER,
        Capability.ACKNOWLEDGE_INCIDENTS,
    )


@pytest.mark.django_db
@pytest.mark.parametrize("username", ["owner", "member", "viewer"])
def test_every_workspace_role_can_view_dashboard(client, users, workspace, username):
    client.force_login(users[username])

    response = client.get(
        reverse("tenancy:dashboard", kwargs={"workspace_slug": workspace.slug})
    )

    assert response.status_code == 200
    assert workspace.name in response.content.decode()


@pytest.mark.django_db
@pytest.mark.parametrize("username", ["member", "viewer"])
@pytest.mark.parametrize("view_name", ["settings", "members", "channels"])
def test_non_owners_cannot_manage_owner_resources(
    client,
    users,
    workspace,
    username,
    view_name,
):
    client.force_login(users[username])

    response = client.post(
        reverse(
            f"tenancy:{view_name}",
            kwargs={"workspace_slug": workspace.slug},
        ),
        {},
    )

    assert response.status_code == 403


@pytest.mark.django_db
def test_owner_can_update_settings_and_create_channel(client, users, workspace):
    client.force_login(users["owner"])
    settings_response = client.post(
        reverse("tenancy:settings", kwargs={"workspace_slug": workspace.slug}),
        {
            "name": "Updated workspace",
            "timezone": "Asia/Phnom_Penh",
            "default_cron_expression": "*/10 * * * *",
            "default_request_timeout_seconds": 8,
            "default_failure_threshold": 4,
            "incident_auto_close_minutes": 90,
        },
    )
    channel_response = client.post(
        reverse("tenancy:channels", kwargs={"workspace_slug": workspace.slug}),
        {
            "name": "Operations",
            "recipient": "ops@example.test",
            "enabled": "on",
        },
    )

    workspace.refresh_from_db()
    assert settings_response.status_code == 302
    assert channel_response.status_code == 302
    assert workspace.name == "Updated workspace"
    assert workspace.default_failure_threshold == 4
    assert workspace.incident_auto_close_minutes == 90
    assert workspace.email_channels.get().recipient == "ops@example.test"


@pytest.mark.django_db
def test_owner_management_pages_render(client, users, workspace):
    channel = EmailNotificationChannel.objects.create(
        workspace=workspace,
        name="Operations",
        recipient="ops@example.test",
    )
    client.force_login(users["owner"])

    responses = [
        client.get(
            reverse("tenancy:settings", kwargs={"workspace_slug": workspace.slug})
        ),
        client.get(
            reverse("tenancy:members", kwargs={"workspace_slug": workspace.slug})
        ),
        client.get(
            reverse("tenancy:channels", kwargs={"workspace_slug": workspace.slug})
        ),
        client.get(
            reverse(
                "tenancy:channel-edit",
                kwargs={"workspace_slug": workspace.slug, "channel_id": channel.pk},
            )
        ),
    ]

    assert all(response.status_code == 200 for response in responses)


@pytest.mark.django_db
def test_cross_workspace_slug_and_object_identifiers_return_404(
    client,
    users,
    workspace,
):
    other_workspace = create_workspace(
        creator=users["second-owner"],
        name="Other workspace",
        slug="other",
    )
    other_channel = EmailNotificationChannel.objects.create(
        workspace=other_workspace,
        name="Other operations",
        recipient="other@example.test",
    )
    other_membership = WorkspaceMembership.objects.get(
        workspace=other_workspace,
        user=users["second-owner"],
    )
    client.force_login(users["owner"])

    inaccessible_workspace = client.get(
        reverse("tenancy:dashboard", kwargs={"workspace_slug": other_workspace.slug})
    )
    channel_response = client.post(
        reverse(
            "tenancy:channel-toggle",
            kwargs={
                "workspace_slug": workspace.slug,
                "channel_id": other_channel.pk,
            },
        )
    )
    membership_response = client.post(
        reverse(
            "tenancy:member-remove",
            kwargs={
                "workspace_slug": workspace.slug,
                "membership_id": other_membership.pk,
            },
        )
    )

    assert inaccessible_workspace.status_code == 404
    assert channel_response.status_code == 404
    assert membership_response.status_code == 404


@pytest.mark.django_db
def test_workspace_switch_requires_membership_and_updates_session(
    client,
    users,
    workspace,
):
    other_workspace = create_workspace(
        creator=users["second-owner"],
        name="Other workspace",
        slug="other",
    )
    client.force_login(users["owner"])

    selected = client.post(
        reverse("tenancy:workspace-switch", kwargs={"workspace_slug": workspace.slug})
    )
    rejected = client.post(
        reverse(
            "tenancy:workspace-switch",
            kwargs={"workspace_slug": other_workspace.slug},
        )
    )

    assert selected.status_code == 302
    assert client.session["active_workspace_id"] == workspace.pk
    assert rejected.status_code == 404


@pytest.mark.django_db
def test_final_owner_cannot_be_demoted_or_removed(users, workspace):
    owner_membership = WorkspaceMembership.objects.get(
        workspace=workspace,
        user=users["owner"],
    )

    with pytest.raises(FinalOwnerError):
        change_membership_role(
            actor=users["owner"],
            workspace=workspace,
            membership=owner_membership,
            role=WorkspaceMembership.Role.MEMBER,
        )
    with pytest.raises(FinalOwnerError):
        remove_workspace_member(
            actor=users["owner"],
            workspace=workspace,
            membership=owner_membership,
        )

    owner_membership.refresh_from_db()
    assert owner_membership.role == WorkspaceMembership.Role.OWNER


@pytest.mark.django_db
def test_owner_can_be_demoted_when_another_owner_remains(users, workspace):
    second_owner = WorkspaceMembership.objects.create(
        workspace=workspace,
        user=users["second-owner"],
        role=WorkspaceMembership.Role.OWNER,
    )
    first_owner = WorkspaceMembership.objects.get(
        workspace=workspace,
        user=users["owner"],
    )

    changed = change_membership_role(
        actor=users["second-owner"],
        workspace=workspace,
        membership=first_owner,
        role=WorkspaceMembership.Role.MEMBER,
    )

    assert changed.role == WorkspaceMembership.Role.MEMBER
    assert WorkspaceMembership.objects.filter(
        pk=second_owner.pk,
        role=WorkspaceMembership.Role.OWNER,
    ).exists()


@pytest.mark.django_db
def test_service_authorization_cannot_be_bypassed_by_member(users, workspace):
    with pytest.raises(PermissionDenied):
        update_workspace(
            actor=users["member"],
            workspace=workspace,
            name="Unauthorized rename",
        )

    workspace.refresh_from_db()
    assert workspace.name == "Primary workspace"


@pytest.mark.django_db
def test_admin_queryset_is_membership_scoped_for_non_superuser(users, workspace):
    other_workspace = create_workspace(
        creator=users["second-owner"],
        name="Other workspace",
        slug="other",
    )
    staff_user = users["viewer"]
    staff_user.is_staff = True
    staff_user.save(update_fields=("is_staff",))
    request = RequestFactory().get("/admin/tenancy/workspace/")
    request.user = staff_user
    model_admin = WorkspaceAdmin(Workspace, admin.site)

    assert list(model_admin.get_queryset(request)) == [workspace]


def test_admin_registers_only_workspace_for_tenancy():
    assert Workspace in admin.site._registry
    assert WorkspaceMembership not in admin.site._registry
    assert EmailNotificationChannel not in admin.site._registry


@pytest.mark.django_db
def test_membership_inline_rejects_removing_the_final_owner(users, workspace):
    memberships = list(workspace.memberships.order_by("pk"))
    data = {
        "memberships-TOTAL_FORMS": str(len(memberships)),
        "memberships-INITIAL_FORMS": str(len(memberships)),
        "memberships-MIN_NUM_FORMS": "0",
        "memberships-MAX_NUM_FORMS": "1000",
    }
    for index, membership in enumerate(memberships):
        role = membership.role
        if role == WorkspaceMembership.Role.OWNER:
            role = WorkspaceMembership.Role.MEMBER
        data.update(
            {
                f"memberships-{index}-id": str(membership.pk),
                f"memberships-{index}-user": str(membership.user_id),
                f"memberships-{index}-role": role,
            }
        )
    formset_class = inlineformset_factory(
        Workspace,
        WorkspaceMembership,
        formset=WorkspaceMembershipInlineFormSet,
        fields=("user", "role"),
        extra=0,
        can_delete=True,
    )
    formset = formset_class(
        data=data,
        instance=workspace,
        prefix="memberships",
    )

    assert not formset.is_valid()
    assert "at least one Owner" in str(formset.non_form_errors())
