from zoneinfo import ZoneInfo

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from monitoring.forms import MonitorForm
from monitoring.models import Monitor
from monitoring.services import (
    create_monitor,
    pause_monitor,
    resume_monitor,
    update_monitor,
)
from tenancy.rbac import (
    Capability,
    workspace_object_or_404,
    workspace_permission_required,
)


@workspace_permission_required(Capability.VIEW)
def monitor_list(request: HttpRequest, workspace_slug: str) -> HttpResponse:
    return render(
        request,
        "monitoring/monitor_list.html",
        {
            "workspace": request.workspace,
            "membership": request.workspace_membership,
            "monitors": request.workspace.monitors.all(),
        },
    )


@workspace_permission_required(Capability.MANAGE_MONITORS)
def monitor_create(request: HttpRequest, workspace_slug: str) -> HttpResponse:
    workspace = request.workspace
    with timezone.override(ZoneInfo(workspace.timezone)):
        form = MonitorForm(request.POST or None, workspace=workspace)
        if request.method == "POST" and form.is_valid():
            monitor = create_monitor(
                actor=request.user,
                workspace=workspace,
                **form.cleaned_data,
            )
            messages.success(request, "Monitor created as a draft.")
            return redirect(
                "monitoring:detail",
                workspace_slug=workspace.slug,
                monitor_id=monitor.pk,
            )
        return render(
            request,
            "monitoring/monitor_form.html",
            {"workspace": workspace, "form": form, "monitor": None},
        )


@workspace_permission_required(Capability.VIEW)
def monitor_detail(
    request: HttpRequest,
    workspace_slug: str,
    monitor_id: int,
) -> HttpResponse:
    workspace = request.workspace
    monitor = workspace_object_or_404(Monitor, workspace, pk=monitor_id)
    return render(
        request,
        "monitoring/monitor_detail.html",
        {
            "workspace": workspace,
            "membership": request.workspace_membership,
            "monitor": monitor,
            "checks": monitor.checks.all()[:50],
        },
    )


@workspace_permission_required(Capability.MANAGE_MONITORS)
def monitor_edit(
    request: HttpRequest,
    workspace_slug: str,
    monitor_id: int,
) -> HttpResponse:
    workspace = request.workspace
    monitor = workspace_object_or_404(Monitor, workspace, pk=monitor_id)
    with timezone.override(ZoneInfo(workspace.timezone)):
        form = MonitorForm(request.POST or None, instance=monitor, workspace=workspace)
        if request.method == "POST" and form.is_valid():
            monitor = update_monitor(
                actor=request.user,
                workspace=workspace,
                monitor=monitor,
                **form.cleaned_data,
            )
            messages.success(request, "Monitor updated.")
            return redirect(
                "monitoring:detail",
                workspace_slug=workspace.slug,
                monitor_id=monitor.pk,
            )
        return render(
            request,
            "monitoring/monitor_form.html",
            {"workspace": workspace, "form": form, "monitor": monitor},
        )


def _lifecycle_action(request, workspace_slug, monitor_id, action):
    workspace = request.workspace
    monitor = workspace_object_or_404(Monitor, workspace, pk=monitor_id)
    try:
        action(actor=request.user, workspace=workspace, monitor=monitor)
    except ValidationError as exc:
        messages.error(request, exc.message)
    else:
        messages.success(request, "Monitor schedule updated.")
    return redirect(
        "monitoring:detail",
        workspace_slug=workspace.slug,
        monitor_id=monitor.pk,
    )


@require_POST
@workspace_permission_required(Capability.MANAGE_MONITORS)
def monitor_pause(
    request: HttpRequest,
    workspace_slug: str,
    monitor_id: int,
) -> HttpResponse:
    return _lifecycle_action(request, workspace_slug, monitor_id, pause_monitor)


@require_POST
@workspace_permission_required(Capability.MANAGE_MONITORS)
def monitor_resume(
    request: HttpRequest,
    workspace_slug: str,
    monitor_id: int,
) -> HttpResponse:
    return _lifecycle_action(request, workspace_slug, monitor_id, resume_monitor)
