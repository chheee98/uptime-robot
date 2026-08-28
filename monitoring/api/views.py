from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from monitoring.api.serializers import (
    MonitorCheckSerializer,
    MonitoringActionResultSerializer,
    MonitorReadSerializer,
    MonitorWriteSerializer,
)
from monitoring.models import Monitor
from monitoring.services import (
    activate_ready_monitors,
    create_monitor,
    enqueue_ready_monitor_checks,
    pause_workspace_monitors,
    update_monitor,
)
from tenancy.api.permissions import WorkspaceAccessMixin
from tenancy.rbac import Capability


class MonitorViewSet(
    WorkspaceAccessMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.CreateModelMixin,
    mixins.UpdateModelMixin,
    viewsets.GenericViewSet,
):
    permission_classes = [IsAuthenticated]
    default_capability = Capability.VIEW
    capability_by_action = {
        "create": Capability.MANAGE_MONITORS,
        "update": Capability.MANAGE_MONITORS,
        "partial_update": Capability.MANAGE_MONITORS,
    }
    http_method_names = ["get", "post", "put", "patch", "head", "options"]

    def get_queryset(self):
        if not hasattr(self, "workspace"):
            return Monitor.objects.none()
        queryset = self.workspace.monitors.all()
        for parameter, choices in (
            ("health", Monitor.Health.values),
            ("status", Monitor.Status.values),
            ("schedule_mode", Monitor.ScheduleMode.values),
        ):
            value = self.request.query_params.get(parameter)
            if value:
                if value not in choices:
                    raise ValidationError({parameter: "Select a valid value."})
                queryset = queryset.filter(**{parameter: value})
        ready = self.request.query_params.get("ready")
        if ready is not None:
            if ready.lower() not in {"true", "false"}:
                raise ValidationError({"ready": "Use true or false."})
            queryset = queryset.filter(ready=ready.lower() == "true")
        ordering = self.request.query_params.get("ordering")
        allowed_ordering = {"name", "-name", "updated_at", "-updated_at"}
        if ordering:
            if ordering not in allowed_ordering:
                raise ValidationError({"ordering": "Select a supported ordering."})
            queryset = queryset.order_by(ordering)
        return queryset

    def get_serializer_class(self):
        if self.action in {"create", "update", "partial_update"}:
            return MonitorWriteSerializer
        if self.action == "checks":
            return MonitorCheckSerializer
        return MonitorReadSerializer

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        monitor = create_monitor(
            actor=request.user,
            workspace=self.workspace,
            **serializer.validated_data,
        )
        return Response(
            MonitorReadSerializer(monitor).data,
            status=status.HTTP_201_CREATED,
        )

    def _update(self, request, partial):
        monitor = self.get_object()
        serializer = self.get_serializer(
            monitor,
            data=request.data,
            partial=partial,
        )
        serializer.is_valid(raise_exception=True)
        monitor = update_monitor(
            actor=request.user,
            workspace=self.workspace,
            monitor=monitor,
            **serializer.validated_data,
        )
        return Response(MonitorReadSerializer(monitor).data)

    def update(self, request, *args, **kwargs):
        return self._update(request, partial=False)

    def partial_update(self, request, *args, **kwargs):
        return self._update(request, partial=True)

    @action(detail=True, methods=["get"])
    def checks(self, request, *args, **kwargs):
        monitor = self.get_object()
        queryset = monitor.checks.all()
        execution_mode = request.query_params.get("execution_mode")
        if execution_mode:
            valid_modes = {choice[0] for choice in monitor.checks.model.ExecutionMode.choices}
            if execution_mode not in valid_modes:
                raise ValidationError(
                    {"execution_mode": "Select a valid execution mode."}
                )
            queryset = queryset.filter(execution_mode=execution_mode)
        success = request.query_params.get("success")
        if success is not None:
            if success.lower() not in {"true", "false"}:
                raise ValidationError({"success": "Use true or false."})
            queryset = queryset.filter(success=success.lower() == "true")
        page = self.paginate_queryset(queryset)
        serializer = MonitorCheckSerializer(
            page if page is not None else queryset,
            many=True,
        )
        if page is not None:
            return self.get_paginated_response(serializer.data)
        return Response(serializer.data)


class WorkspaceMonitoringViewSet(WorkspaceAccessMixin, viewsets.GenericViewSet):
    permission_classes = [IsAuthenticated]
    default_capability = Capability.MANAGE_MONITORS
    serializer_class = MonitoringActionResultSerializer
    queryset = Monitor.objects.none()

    def _result(self, count):
        return Response({"affected_count": count}, status=status.HTTP_202_ACCEPTED)

    @action(detail=False, methods=["post"], url_path="run-now")
    def run_now(self, request, *args, **kwargs):
        count = enqueue_ready_monitor_checks(
            actor=request.user,
            workspace=self.workspace,
        )
        return self._result(count)

    @action(detail=False, methods=["post"], url_path="activate-schedules")
    def activate_schedules(self, request, *args, **kwargs):
        count = activate_ready_monitors(
            actor=request.user,
            workspace=self.workspace,
        )
        return self._result(count)

    @action(detail=False, methods=["post"], url_path="pause-schedules")
    def pause_schedules(self, request, *args, **kwargs):
        count = pause_workspace_monitors(
            actor=request.user,
            workspace=self.workspace,
        )
        return self._result(count)
