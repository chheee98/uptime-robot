from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.db.models import Count, Q
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from tenancy.forms import (
    EmailNotificationChannelForm,
    MembershipAddForm,
    MembershipRoleForm,
    WorkspaceCreateForm,
    WorkspaceSettingsForm,
)
from tenancy.models import EmailNotificationChannel, WorkspaceMembership
from tenancy.rbac import (
    Capability,
    workspace_object_or_404,
    workspace_permission_required,
)
from tenancy.services import (
    FinalOwnerError,
    add_workspace_member,
    change_membership_role,
    create_email_channel,
    create_workspace,
    remove_email_channel,
    remove_workspace_member,
    set_email_channel_enabled,
    update_email_channel,
    update_workspace,
)


@login_required
def workspace_list(request: HttpRequest) -> HttpResponse:
    memberships = request.user.workspace_memberships.select_related("workspace")
    return render(request, "tenancy/workspace_list.html", {"memberships": memberships})


@login_required
def workspace_create(request: HttpRequest) -> HttpResponse:
    form = WorkspaceCreateForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        workspace = create_workspace(creator=request.user, **form.cleaned_data)
        request.session["active_workspace_id"] = workspace.pk
        messages.success(request, "Workspace created.")
        return redirect("tenancy:dashboard", workspace_slug=workspace.slug)
    return render(request, "tenancy/workspace_form.html", {"form": form})


@workspace_permission_required(Capability.VIEW)
def dashboard(request: HttpRequest, workspace_slug: str) -> HttpResponse:
    workspace = request.workspace
    summary = workspace.monitors.aggregate(
        total=Count("id"),
        ready_urls=Count("id", filter=Q(ready=True)),
        up=Count("id", filter=Q(health="up")),
        down=Count("id", filter=Q(health="down")),
        active=Count("id", filter=Q(ready=True, status="active")),
    )
    incident_summary = workspace.incidents.aggregate(
        total=Count("id"),
        active=Count("id", filter=Q(recovered_at__isnull=True)),
        awaiting_acknowledgment=Count(
            "id",
            filter=Q(acknowledged_at__isnull=True, closed_at__isnull=True),
        ),
    )
    return render(
        request,
        "tenancy/dashboard.html",
        {
            "workspace": workspace,
            "membership": request.workspace_membership,
            "monitor_summary": summary,
            "incident_summary": incident_summary,
            "recent_monitors": workspace.monitors.order_by("-updated_at")[:5],
            "recent_incidents": workspace.incidents.select_related("monitor")[:5],
        },
    )


@require_POST
@workspace_permission_required(Capability.VIEW)
def workspace_switch(request: HttpRequest, workspace_slug: str) -> HttpResponse:
    request.session["active_workspace_id"] = request.workspace.pk
    return redirect("tenancy:dashboard", workspace_slug=request.workspace.slug)


@workspace_permission_required(Capability.MANAGE_WORKSPACE)
def workspace_settings(request: HttpRequest, workspace_slug: str) -> HttpResponse:
    workspace = request.workspace
    form = WorkspaceSettingsForm(request.POST or None, instance=workspace)
    if request.method == "POST" and form.is_valid():
        workspace = update_workspace(
            actor=request.user,
            workspace=workspace,
            **form.cleaned_data,
        )
        messages.success(request, "Workspace settings updated.")
        return redirect("tenancy:settings", workspace_slug=workspace.slug)
    return render(
        request,
        "tenancy/workspace_settings.html",
        {"workspace": workspace, "form": form},
    )


@workspace_permission_required(Capability.MANAGE_MEMBERS)
def member_list(request: HttpRequest, workspace_slug: str) -> HttpResponse:
    workspace = request.workspace
    form = MembershipAddForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            add_workspace_member(
                actor=request.user,
                workspace=workspace,
                user=form.get_user(),
                role=form.cleaned_data["role"],
            )
        except (IntegrityError, ValidationError):
            form.add_error("username", "That user already belongs to this workspace.")
        else:
            messages.success(request, "Workspace member added.")
            return redirect("tenancy:members", workspace_slug=workspace.slug)
    memberships = workspace.memberships.select_related("user")
    return render(
        request,
        "tenancy/member_list.html",
        {
            "workspace": workspace,
            "memberships": memberships,
            "role_choices": WorkspaceMembership.Role.choices,
            "form": form,
        },
    )


@require_POST
@workspace_permission_required(Capability.MANAGE_MEMBERS)
def member_role_update(
    request: HttpRequest,
    workspace_slug: str,
    membership_id: int,
) -> HttpResponse:
    workspace = request.workspace
    membership = workspace_object_or_404(
        WorkspaceMembership,
        workspace,
        pk=membership_id,
    )
    form = MembershipRoleForm(request.POST, instance=membership)
    if form.is_valid():
        try:
            change_membership_role(
                actor=request.user,
                workspace=workspace,
                membership=membership,
                role=form.cleaned_data["role"],
            )
        except FinalOwnerError as exc:
            messages.error(request, exc.message)
        else:
            messages.success(request, "Member role updated.")
    else:
        messages.error(request, "Select a valid role.")
    return redirect("tenancy:members", workspace_slug=workspace.slug)


@require_POST
@workspace_permission_required(Capability.MANAGE_MEMBERS)
def member_remove(
    request: HttpRequest,
    workspace_slug: str,
    membership_id: int,
) -> HttpResponse:
    workspace = request.workspace
    membership = workspace_object_or_404(
        WorkspaceMembership,
        workspace,
        pk=membership_id,
    )
    try:
        remove_workspace_member(
            actor=request.user,
            workspace=workspace,
            membership=membership,
        )
    except FinalOwnerError as exc:
        messages.error(request, exc.message)
    else:
        messages.success(request, "Workspace member removed.")
    return redirect("tenancy:members", workspace_slug=workspace.slug)


@workspace_permission_required(Capability.MANAGE_CHANNELS)
def channel_list(request: HttpRequest, workspace_slug: str) -> HttpResponse:
    workspace = request.workspace
    form = EmailNotificationChannelForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            create_email_channel(
                actor=request.user,
                workspace=workspace,
                **form.cleaned_data,
            )
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            messages.success(request, "Email channel added.")
            return redirect("tenancy:channels", workspace_slug=workspace.slug)
    return render(
        request,
        "tenancy/channel_list.html",
        {
            "workspace": workspace,
            "channels": workspace.email_channels.all(),
            "form": form,
        },
    )


@require_POST
@workspace_permission_required(Capability.MANAGE_CHANNELS)
def channel_toggle(
    request: HttpRequest,
    workspace_slug: str,
    channel_id: int,
) -> HttpResponse:
    workspace = request.workspace
    channel = workspace_object_or_404(
        EmailNotificationChannel,
        workspace,
        pk=channel_id,
    )
    set_email_channel_enabled(
        actor=request.user,
        workspace=workspace,
        channel=channel,
        enabled=not channel.enabled,
    )
    messages.success(request, "Email channel updated.")
    return redirect("tenancy:channels", workspace_slug=workspace.slug)


@workspace_permission_required(Capability.MANAGE_CHANNELS)
def channel_edit(
    request: HttpRequest,
    workspace_slug: str,
    channel_id: int,
) -> HttpResponse:
    workspace = request.workspace
    channel = workspace_object_or_404(
        EmailNotificationChannel,
        workspace,
        pk=channel_id,
    )
    form = EmailNotificationChannelForm(request.POST or None, instance=channel)
    if request.method == "POST" and form.is_valid():
        try:
            update_email_channel(
                actor=request.user,
                workspace=workspace,
                channel=channel,
                **form.cleaned_data,
            )
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            messages.success(request, "Email channel updated.")
            return redirect("tenancy:channels", workspace_slug=workspace.slug)
    return render(
        request,
        "tenancy/channel_form.html",
        {"workspace": workspace, "channel": channel, "form": form},
    )


@require_POST
@workspace_permission_required(Capability.MANAGE_CHANNELS)
def channel_remove(
    request: HttpRequest,
    workspace_slug: str,
    channel_id: int,
) -> HttpResponse:
    workspace = request.workspace
    channel = workspace_object_or_404(
        EmailNotificationChannel,
        workspace,
        pk=channel_id,
    )
    remove_email_channel(
        actor=request.user,
        workspace=workspace,
        channel=channel,
    )
    messages.success(request, "Email channel removed.")
    return redirect("tenancy:channels", workspace_slug=workspace.slug)
