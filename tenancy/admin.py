from django.contrib import admin
from django.core.exceptions import ValidationError
from django.db.models import QuerySet
from django.forms.models import BaseInlineFormSet
from django.http import HttpRequest

from monitoring.forms import MonitorForm
from monitoring.models import Monitor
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
    )
    search_fields = ("name", "slug")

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

    def get_actions(self, request: HttpRequest) -> dict:
        actions = super().get_actions(request)
        if not request.user.is_superuser:
            actions.pop("delete_selected", None)
        return actions
