from django.db import connection
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect


def index(request: HttpRequest) -> HttpResponse:
    if not request.user.is_authenticated:
        return redirect("login")
    active_workspace_id = request.session.get("active_workspace_id")
    memberships = request.user.workspace_memberships.select_related("workspace")
    membership = memberships.filter(workspace_id=active_workspace_id).first()
    if membership is None:
        membership = memberships.first()
    if membership is None:
        return redirect("tenancy:workspace-list")
    return redirect("tenancy:dashboard", workspace_slug=membership.workspace.slug)


def health(request: HttpRequest) -> JsonResponse:
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except Exception:
        return JsonResponse({"status": "unhealthy", "database": "down"}, status=503)
    return JsonResponse({"status": "ok", "database": "up"})
