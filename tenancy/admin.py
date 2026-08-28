from django.contrib import admin
from django.contrib.admin.options import ActionLocation
from django.core.exceptions import ValidationError
from django.db.models import QuerySet
from django.forms.models import BaseInlineFormSet
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect

from monitoring.forms import MonitorForm
from monitoring.models import Monitor
from monitoring.services import (
    activate_ready_monitors,
    enqueue_ready_monitor_checks,
    pause_workspace_monitors,
)
from tenancy.models import EmailNotificationChannel, Workspace, WorkspaceMembership


class WorkspaceMembershipInlineFormSet(BaseInlineFormSet):
    def clean(self) -> None:
        super().clean()
        if any(self.errors):
            return

        owner_count = sum(
            1
            for form in self.forms
            if form.cleaned_data
            and not form.cleaned_data.get("DELETE", False)
            and form.cleaned_data.get("role") == WorkspaceMembership.Role.OWNER
        )
        if owner_count == 0:
            raise ValidationError(
                "A workspace must always have at least one Owner."
            )


class WorkspaceMembershipInline(admin.TabularInline):
    model = WorkspaceMembership
    formset = WorkspaceMembershipInlineFormSet
    extra = 1
    fields = ("user", "role")


class EmailNotificationChannelInline(admin.TabularInline):
    model = EmailNotificationChannel
    extra = 1
    fields = ("name", "recipient", "enabled")


class MonitorInline(admin.TabularInline):
    model = Monitor
    form = MonitorForm
    extra = 1
    show_change_link = True
    fields = (
        "ready",
        "name",
        "url",
        "schedule_mode",
        "status",
        "health",
        "cron_expression",
        "starts_at",
        "ends_at",
        "max_checks",
        "timeout_seconds",
        "failure_threshold",
        "expected_status_min",
        "expected_status_max",
        "next_check_at",
    )
    readonly_fields = ("status", "health", "next_check_at")


@admin.register(Workspace)
class WorkspaceAdmin(admin.ModelAdmin):
    change_form_template = "admin/tenancy/workspace/change_form.html"
    inlines = (
        MonitorInline,
        WorkspaceMembershipInline,
        EmailNotificationChannelInline,
    )
    list_display = (
        "name",
        "slug",
        "timezone",
        "default_cron_expression",
        "default_failure_threshold",
        "incident_auto_close_minutes",
    )
    search_fields = ("name", "slug")

    def get_readonly_fields(
        self,
        request: HttpRequest,
        obj: Workspace | None = None,
    ) -> tuple[str, ...]:
        return ("slug",) if obj is not None else ()

    def render_change_form(
        self,
        request: HttpRequest,
        context: dict,
        *args,
        **kwargs,
    ) -> HttpResponse:
        workspace = context.get("original")
        context["can_operate_workspace_monitoring"] = bool(
            workspace
            and WorkspaceMembership.objects.filter(
                workspace=workspace,
                user=request.user,
                role__in=(
                    WorkspaceMembership.Role.OWNER,
                    WorkspaceMembership.Role.MEMBER,
                ),
            ).exists()
        )
        return super().render_change_form(request, context, *args, **kwargs)

    def response_change(
        self,
        request: HttpRequest,
        obj: Workspace,
    ) -> HttpResponse:
        if "_run_ready" in request.POST:
            count = enqueue_ready_monitor_checks(actor=request.user, workspace=obj)
            self.message_user(request, f"Queued {count} ready URL check(s).")
            return redirect(request.path)
        if "_activate_ready" in request.POST:
            count = activate_ready_monitors(actor=request.user, workspace=obj)
            self.message_user(request, f"Activated {count} ready cron schedule(s).")
            return redirect(request.path)
        if "_pause_workspace" in request.POST:
            count = pause_workspace_monitors(actor=request.user, workspace=obj)
            self.message_user(request, f"Paused {count} cron schedule(s).")
            return redirect(request.path)
        return super().response_change(request, obj)

    def get_queryset(self, request: HttpRequest) -> QuerySet:
        queryset = super().get_queryset(request)
        if request.user.is_superuser:
            return queryset
        return queryset.filter(memberships__user=request.user).distinct()

    def _is_owner(self, request: HttpRequest, workspace: Workspace) -> bool:
        if request.user.is_superuser:
            return True
        return WorkspaceMembership.objects.filter(
            workspace=workspace,
            user=request.user,
            role=WorkspaceMembership.Role.OWNER,
        ).exists()

    def has_change_permission(
        self,
        request: HttpRequest,
        obj: Workspace | None = None,
    ) -> bool:
        allowed_by_django = super().has_change_permission(request, obj)
        if not allowed_by_django or obj is None:
            return allowed_by_django
        return self._is_owner(request, obj)

    def has_delete_permission(
        self,
        request: HttpRequest,
        obj: Workspace | None = None,
    ) -> bool:
        allowed_by_django = super().has_delete_permission(request, obj)
        if not allowed_by_django or obj is None:
            return allowed_by_django
        return self._is_owner(request, obj)

    def get_actions(
        self,
        request: HttpRequest,
        action_location: ActionLocation = ActionLocation.CHANGE_LIST,
    ) -> dict:
        actions = super().get_actions(request, action_location)
        if not request.user.is_superuser:
            actions.pop("delete_selected", None)
        return actions
