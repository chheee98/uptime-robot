from django.contrib import messages
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from incidents.models import Incident
from incidents.services import acknowledge_incident
from tenancy.rbac import (
    Capability,
    workspace_object_or_404,
    workspace_permission_required,
)


@workspace_permission_required(Capability.VIEW)
def incident_list(request: HttpRequest, workspace_slug: str) -> HttpResponse:
    incidents = request.workspace.incidents.select_related(
        "monitor",
        "acknowledged_by",
    )
    return render(
        request,
        "incidents/incident_list.html",
        {
            "workspace": request.workspace,
            "membership": request.workspace_membership,
            "incidents": incidents,
        },
    )


@workspace_permission_required(Capability.VIEW)
def incident_detail(
    request: HttpRequest,
    workspace_slug: str,
    incident_id: int,
) -> HttpResponse:
    incident = get_object_or_404(
        Incident.objects.select_related(
            "monitor",
            "trigger_check",
            "acknowledged_by",
        ),
        workspace=request.workspace,
        pk=incident_id,
    )
    return render(
        request,
        "incidents/incident_detail.html",
        {
            "workspace": request.workspace,
            "membership": request.workspace_membership,
            "incident": incident,
            "deliveries": incident.deliveries.select_related("channel"),
        },
    )


@require_POST
@workspace_permission_required(Capability.ACKNOWLEDGE_INCIDENTS)
def incident_acknowledge(
    request: HttpRequest,
    workspace_slug: str,
    incident_id: int,
) -> HttpResponse:
    incident = workspace_object_or_404(
        Incident,
        request.workspace,
        pk=incident_id,
    )
    incident, changed = acknowledge_incident(
        actor=request.user,
        workspace=request.workspace,
        incident=incident,
    )
    if changed:
        messages.success(request, "Incident acknowledged.")
    elif incident.closed_at:
        messages.info(request, "Incident is already closed.")
    else:
        messages.info(request, "Incident was already acknowledged.")
    return redirect(
        "incidents:detail",
        workspace_slug=request.workspace.slug,
        incident_id=incident.pk,
    )
