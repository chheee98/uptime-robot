from django.contrib import admin
from django.db.models import QuerySet
from django.http import HttpRequest

from incidents.models import Incident, NotificationDelivery


class NotificationDeliveryInline(admin.TabularInline):
    model = NotificationDelivery
    extra = 0
    can_delete = False
    fields = (
        "message_kind",
        "channel_name",
        "recipient",
        "state",
        "attempt_count",
        "sent_at",
        "last_error",
    )
    readonly_fields = fields

    def has_add_permission(self, request, obj=None) -> bool:
        return False


@admin.register(Incident)
class IncidentAdmin(admin.ModelAdmin):
    inlines = (NotificationDeliveryInline,)
    list_display = (
        "id",
        "workspace",
        "monitor",
        "display_state",
        "opened_at",
        "acknowledged_at",
        "recovered_at",
        "closed_at",
        "auto_closed_at",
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
        "auto_close_due_at",
        "auto_closed_at",
        "auto_close_task_id",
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


@admin.register(NotificationDelivery)
class NotificationDeliveryAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "workspace",
        "incident",
        "message_kind",
        "recipient",
        "state",
        "attempt_count",
        "sent_at",
    )
    list_filter = ("workspace", "message_kind", "state")
    search_fields = (
        "recipient",
        "channel_name",
        "message_id",
        "task_id",
        "incident__monitor__name",
    )
    list_select_related = ("workspace", "incident", "incident__monitor")
    readonly_fields = (
        "workspace",
        "incident",
        "channel",
        "channel_id_snapshot",
        "channel_name",
        "recipient",
        "message_kind",
        "state",
        "attempt_count",
        "message_id",
        "task_id",
        "last_attempt_at",
        "sent_at",
        "last_error",
        "created_at",
        "updated_at",
    )

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(
        self,
        request: HttpRequest,
        obj: NotificationDelivery | None = None,
    ) -> bool:
        return False

    def has_delete_permission(
        self,
        request: HttpRequest,
        obj: NotificationDelivery | None = None,
    ) -> bool:
        return False

    def get_queryset(self, request: HttpRequest) -> QuerySet:
        queryset = super().get_queryset(request)
        if request.user.is_superuser:
            return queryset
        return queryset.filter(workspace__memberships__user=request.user).distinct()
