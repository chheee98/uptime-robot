from typing import Any

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from tenancy.models import EmailNotificationChannel, Workspace, WorkspaceMembership
from tenancy.rbac import Capability, require_workspace_permission


class FinalOwnerError(ValidationError):
    pass


def _locked_owner_membership(
    user: Any,
    workspace: Workspace,
) -> WorkspaceMembership | None:
    if user.is_superuser:
        return None
    try:
        membership = WorkspaceMembership.objects.select_for_update().get(
            user=user,
            workspace=workspace,
        )
    except WorkspaceMembership.DoesNotExist as exc:
        raise PermissionDenied("You do not belong to this workspace.") from exc
    if membership.role != WorkspaceMembership.Role.OWNER:
        raise PermissionDenied("Only workspace Owners can perform this action.")
    return membership


@transaction.atomic
def create_workspace(*, creator: Any, **workspace_data: Any) -> Workspace:
    workspace = Workspace(**workspace_data)
    workspace.full_clean()
    workspace.save()
    WorkspaceMembership.objects.create(
        workspace=workspace,
        user=creator,
        role=WorkspaceMembership.Role.OWNER,
    )
    return workspace


@transaction.atomic
def add_workspace_member(
    *,
    actor: Any,
    workspace: Workspace,
    user: Any,
    role: str,
) -> WorkspaceMembership:
    _locked_owner_membership(actor, workspace)
    if role not in WorkspaceMembership.Role.values:
        raise ValidationError("Select a valid workspace role.")
    membership = WorkspaceMembership(workspace=workspace, user=user, role=role)
    membership.full_clean()
    membership.save()
    return membership


def _ensure_not_final_owner(membership: WorkspaceMembership) -> None:
    if membership.role != WorkspaceMembership.Role.OWNER:
        return
    other_owner_exists = (
        WorkspaceMembership.objects.select_for_update()
        .filter(
            workspace=membership.workspace,
            role=WorkspaceMembership.Role.OWNER,
        )
        .exclude(pk=membership.pk)
        .exists()
    )
    if not other_owner_exists:
        raise FinalOwnerError("A workspace must always have at least one Owner.")


@transaction.atomic
def change_membership_role(
    *,
    actor: Any,
    workspace: Workspace,
    membership: WorkspaceMembership,
    role: str,
) -> WorkspaceMembership:
    _locked_owner_membership(actor, workspace)
    if role not in WorkspaceMembership.Role.values:
        raise ValidationError("Select a valid workspace role.")
    locked_membership = WorkspaceMembership.objects.select_for_update().get(
        pk=membership.pk,
        workspace=workspace,
    )
    demotes_owner = (
        locked_membership.role == WorkspaceMembership.Role.OWNER
        and role != locked_membership.role
    )
    if demotes_owner:
        _ensure_not_final_owner(locked_membership)
    locked_membership.role = role
    locked_membership.save(update_fields=("role", "updated_at"))
    return locked_membership


@transaction.atomic
def remove_workspace_member(
    *,
    actor: Any,
    workspace: Workspace,
    membership: WorkspaceMembership,
) -> None:
    _locked_owner_membership(actor, workspace)
    locked_membership = WorkspaceMembership.objects.select_for_update().get(
        pk=membership.pk,
        workspace=workspace,
    )
    _ensure_not_final_owner(locked_membership)
    locked_membership.delete()


@transaction.atomic
def update_workspace(*, actor: Any, workspace: Workspace, **changes: Any) -> Workspace:
    require_workspace_permission(actor, workspace, Capability.MANAGE_WORKSPACE)
    locked_workspace = Workspace.objects.select_for_update().get(pk=workspace.pk)
    allowed_fields = {
        "name",
        "timezone",
        "default_cron_expression",
        "default_request_timeout_seconds",
        "default_failure_threshold",
        "incident_auto_close_minutes",
    }
    unknown_fields = set(changes) - allowed_fields
    if unknown_fields:
        fields = ", ".join(sorted(unknown_fields))
        raise TypeError(f"Unsupported workspace fields: {fields}")
    for field, value in changes.items():
        setattr(locked_workspace, field, value)
    locked_workspace.full_clean()
    locked_workspace.save(update_fields=(*changes.keys(), "updated_at"))
    return locked_workspace


@transaction.atomic
def create_email_channel(
    *,
    actor: Any,
    workspace: Workspace,
    **channel_data: Any,
) -> EmailNotificationChannel:
    require_workspace_permission(actor, workspace, Capability.MANAGE_CHANNELS)
    channel = EmailNotificationChannel(workspace=workspace, **channel_data)
    channel.full_clean()
    channel.save()
    return channel


@transaction.atomic
def set_email_channel_enabled(
    *,
    actor: Any,
    workspace: Workspace,
    channel: EmailNotificationChannel,
    enabled: bool,
) -> EmailNotificationChannel:
    require_workspace_permission(actor, workspace, Capability.MANAGE_CHANNELS)
    locked_channel = EmailNotificationChannel.objects.select_for_update().get(
        pk=channel.pk,
        workspace=workspace,
    )
    locked_channel.enabled = enabled
    locked_channel.save(update_fields=("enabled", "updated_at"))
    return locked_channel


@transaction.atomic
def update_email_channel(
    *,
    actor: Any,
    workspace: Workspace,
    channel: EmailNotificationChannel,
    **changes: Any,
) -> EmailNotificationChannel:
    require_workspace_permission(actor, workspace, Capability.MANAGE_CHANNELS)
    locked_channel = EmailNotificationChannel.objects.select_for_update().get(
        pk=channel.pk,
        workspace=workspace,
    )
    allowed_fields = {"name", "recipient", "enabled"}
    unknown_fields = set(changes) - allowed_fields
    if unknown_fields:
        fields = ", ".join(sorted(unknown_fields))
        raise TypeError(f"Unsupported channel fields: {fields}")
    for field, value in changes.items():
        setattr(locked_channel, field, value)
    locked_channel.full_clean()
    locked_channel.save(update_fields=(*changes.keys(), "updated_at"))
    return locked_channel


@transaction.atomic
def remove_email_channel(
    *,
    actor: Any,
    workspace: Workspace,
    channel: EmailNotificationChannel,
) -> None:
    require_workspace_permission(actor, workspace, Capability.MANAGE_CHANNELS)
    locked_channel = EmailNotificationChannel.objects.select_for_update().get(
        pk=channel.pk,
        workspace=workspace,
    )
    locked_channel.delete()
