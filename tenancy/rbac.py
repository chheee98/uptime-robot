from collections.abc import Callable
from enum import StrEnum
from functools import wraps
from typing import Any

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Model
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404

from tenancy.models import Workspace, WorkspaceMembership


class Capability(StrEnum):
    VIEW = "view"
    MANAGE_MONITORS = "manage_monitors"
    ACKNOWLEDGE_INCIDENTS = "acknowledge_incidents"
    MANAGE_WORKSPACE = "manage_workspace"
    MANAGE_CHANNELS = "manage_channels"
    MANAGE_MEMBERS = "manage_members"


ROLE_CAPABILITIES = {
    WorkspaceMembership.Role.OWNER: frozenset(Capability),
    WorkspaceMembership.Role.MEMBER: frozenset(
        {
            Capability.VIEW,
            Capability.MANAGE_MONITORS,
            Capability.ACKNOWLEDGE_INCIDENTS,
        }
    ),
    WorkspaceMembership.Role.VIEWER: frozenset({Capability.VIEW}),
}


def role_allows(role: str, capability: Capability) -> bool:
    return capability in ROLE_CAPABILITIES.get(role, frozenset())


def resolve_workspace_membership(
    user: Any,
    workspace_slug: str,
) -> WorkspaceMembership:
    if not user.is_authenticated:
        raise Http404
    return get_object_or_404(
        WorkspaceMembership.objects.select_related("workspace"),
        user=user,
        workspace__slug=workspace_slug,
    )


def require_workspace_permission(
    user: Any,
    workspace: Workspace,
    capability: Capability,
) -> WorkspaceMembership:
    try:
        membership = WorkspaceMembership.objects.get(user=user, workspace=workspace)
    except WorkspaceMembership.DoesNotExist as exc:
        raise PermissionDenied("You do not belong to this workspace.") from exc
    if not role_allows(membership.role, capability):
        raise PermissionDenied("Your workspace role does not allow this action.")
    return membership


def workspace_permission_required(capability: Capability) -> Callable:
    def decorator(view: Callable) -> Callable:
        @login_required
        @wraps(view)
        def wrapped(
            request: HttpRequest,
            workspace_slug: str,
            *args: Any,
            **kwargs: Any,
        ) -> HttpResponse:
            membership = resolve_workspace_membership(request.user, workspace_slug)
            if not role_allows(membership.role, capability):
                raise PermissionDenied("Your workspace role does not allow this action.")
            request.workspace = membership.workspace
            request.workspace_membership = membership
            return view(request, workspace_slug, *args, **kwargs)

        return wrapped

    return decorator


def workspace_object_or_404(
    model: type[Model],
    workspace: Workspace,
    **lookup: Any,
) -> Model:
    """Resolve a tenant-owned object without disclosing cross-workspace identifiers."""
    return get_object_or_404(model, workspace=workspace, **lookup)
