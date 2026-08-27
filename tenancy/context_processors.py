from django.http import HttpRequest

from tenancy.models import WorkspaceMembership


def workspace_navigation(request: HttpRequest) -> dict:
    if not request.user.is_authenticated:
        return {"workspace_navigation": ()}
    memberships = WorkspaceMembership.objects.filter(user=request.user).select_related(
        "workspace"
    )
    return {"workspace_navigation": memberships}
