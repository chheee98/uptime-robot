from zoneinfo import ZoneInfo

from django.contrib import messages
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from monitoring.forms import MonitorForm
from monitoring.models import Monitor
from monitoring.services import (
    activate_ready_monitors,
    create_monitor,
    enqueue_ready_monitor_checks,
    pause_workspace_monitors,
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


@require_POST
@workspace_permission_required(Capability.MANAGE_MONITORS)
def workspace_activate_schedules(
    request: HttpRequest, workspace_slug: str
) -> HttpResponse:
    count = activate_ready_monitors(actor=request.user, workspace=request.workspace)
    messages.success(request, f"Activated {count} ready cron schedule(s).")
    return redirect("tenancy:dashboard", workspace_slug=request.workspace.slug)


@require_POST
@workspace_permission_required(Capability.MANAGE_MONITORS)
def workspace_pause_schedules(
    request: HttpRequest, workspace_slug: str
) -> HttpResponse:
    count = pause_workspace_monitors(actor=request.user, workspace=request.workspace)
    messages.success(request, f"Paused {count} cron schedule(s).")
    return redirect("tenancy:dashboard", workspace_slug=request.workspace.slug)


@require_POST
@workspace_permission_required(Capability.MANAGE_MONITORS)
def workspace_run_now(request: HttpRequest, workspace_slug: str) -> HttpResponse:
    count = enqueue_ready_monitor_checks(
        actor=request.user,
        workspace=request.workspace,
    )
    messages.success(request, f"Queued {count} ready URL check(s).")
    return redirect("tenancy:dashboard", workspace_slug=request.workspace.slug)
