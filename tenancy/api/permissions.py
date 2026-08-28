from rest_framework.exceptions import PermissionDenied

from tenancy.rbac import Capability, resolve_workspace_membership, role_allows


class WorkspaceAccessMixin:
    """Resolve one membership before a nested workspace API action."""

    default_capability = Capability.VIEW
    capability_by_action: dict[str, Capability] = {}

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        membership = resolve_workspace_membership(
            request.user,
            self.kwargs["workspace_slug"],
        )
        capability = self.capability_by_action.get(
            getattr(self, "action", ""),
            self.default_capability,
        )
        if not role_allows(membership.role, capability):
            raise PermissionDenied("Your workspace role does not allow this action.")
        self.workspace = membership.workspace
        self.workspace_membership = membership
        request.workspace = membership.workspace
        request.workspace_membership = membership

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context.update(
            workspace=getattr(self, "workspace", None),
            workspace_membership=getattr(self, "workspace_membership", None),
        )
        return context
