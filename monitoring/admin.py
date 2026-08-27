from django.contrib import admin
from django.contrib.admin.options import ActionLocation
from django.db.models import QuerySet
from django.http import HttpRequest

from monitoring.forms import MonitorForm
from monitoring.models import Monitor, MonitorCheck
from tenancy.models import Workspace, WorkspaceMembership


class MonitorCheckInline(admin.TabularInline):
    model = MonitorCheck
    extra = 0
    can_delete = False
    fields = (
        "execution_mode",
        "scheduled_for",
        "checked_at",
        "success",
        "status_code",
        "latency_ms",
        "failure_reason",
    )
    readonly_fields = fields

    def has_add_permission(self, request, obj=None) -> bool:
        return False


class MonitorAdminForm(MonitorForm):
    class Meta(MonitorForm.Meta):
        fields = ("workspace", *MonitorForm.Meta.fields)


@admin.register(Monitor)
class MonitorAdmin(admin.ModelAdmin):
    form = MonitorAdminForm
    inlines = (MonitorCheckInline,)
    readonly_fields = (
        "status",
        "health",
        "completed_checks",
        "next_check_at",
        "last_check_at",
        "consecutive_failures",
    )
    list_display = (
        "name",
        "workspace",
        "ready",
        "schedule_mode",
        "status",
        "health",
        "next_check_at",
    )
    list_filter = ("ready", "schedule_mode", "status", "health", "workspace")
    search_fields = ("name", "url", "workspace__name")
    list_select_related = ("workspace",)

    def get_model_perms(self, request: HttpRequest) -> dict:
        """Keep direct change pages for inline links without a duplicate app menu."""
        return {}

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def get_queryset(self, request: HttpRequest) -> QuerySet:
        queryset = super().get_queryset(request)
        if request.user.is_superuser:
            return queryset
        return queryset.filter(workspace__memberships__user=request.user).distinct()

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "workspace" and not request.user.is_superuser:
            kwargs["queryset"] = Workspace.objects.filter(
                memberships__user=request.user,
                memberships__role__in=(
                    WorkspaceMembership.Role.OWNER,
                    WorkspaceMembership.Role.MEMBER,
                ),
            ).distinct()
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def _can_manage(self, request: HttpRequest, monitor: Monitor) -> bool:
        if request.user.is_superuser:
            return True
        return WorkspaceMembership.objects.filter(
            workspace=monitor.workspace,
            user=request.user,
            role__in=(
                WorkspaceMembership.Role.OWNER,
                WorkspaceMembership.Role.MEMBER,
            ),
        ).exists()

    def has_change_permission(
        self,
        request: HttpRequest,
        obj: Monitor | None = None,
    ) -> bool:
        allowed_by_django = super().has_change_permission(request, obj)
        if not allowed_by_django or obj is None:
            return allowed_by_django
        return self._can_manage(request, obj)

    def has_delete_permission(
        self,
        request: HttpRequest,
        obj: Monitor | None = None,
    ) -> bool:
        allowed_by_django = super().has_delete_permission(request, obj)
        if not allowed_by_django or obj is None:
            return allowed_by_django
        return self._can_manage(request, obj)

    def get_actions(
        self,
        request: HttpRequest,
        action_location: ActionLocation = ActionLocation.CHANGE_LIST,
    ) -> dict:
        actions = super().get_actions(request, action_location)
        if not request.user.is_superuser:
            actions.pop("delete_selected", None)
        return actions
