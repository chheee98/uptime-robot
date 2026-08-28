from django.contrib import admin
from django.db.models import QuerySet
from django.http import HttpRequest

from incidents.models import Incident


@admin.register(Incident)
class IncidentAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "workspace",
        "monitor",
        "display_state",
        "opened_at",
        "acknowledged_at",
        "recovered_at",
        "closed_at",
    )
    list_filter = ("workspace", "opened_at", "acknowledged_at", "recovered_at")
    search_fields = (
        "monitor__name",
        "monitor__url",
        "workspace__name",
        "failure_summary",
        "workflow_task_id",
    )
    list_select_related = ("workspace", "monitor", "acknowledged_by")
    readonly_fields = (
        "workspace",
        "monitor",
        "trigger_check",
        "display_state",
        "opened_at",
        "acknowledged_at",
        "acknowledged_by",
        "recovered_at",
        "closed_at",
        "failure_summary",
        "workflow_task_id",
        "created_at",
        "updated_at",
    )

    @admin.display(description="State")
    def display_state(self, incident: Incident) -> str:
        return incident.get_state_display()

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(
        self,
        request: HttpRequest,
        obj: Incident | None = None,
    ) -> bool:
        return False

    def has_delete_permission(
        self,
        request: HttpRequest,
        obj: Incident | None = None,
    ) -> bool:
        return False

    def get_queryset(self, request: HttpRequest) -> QuerySet:
        queryset = super().get_queryset(request)
        if request.user.is_superuser:
            return queryset
        return queryset.filter(workspace__memberships__user=request.user).distinct()
