from functools import lru_cache
from zoneinfo import available_timezones

from django.db.models import Count, Prefetch, Q
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from monitoring.models import Monitor
from tenancy.api.permissions import WorkspaceAccessMixin
from tenancy.api.serializers import (
    EmailChannelReadSerializer,
    MembershipReadSerializer,
    TimezoneAutocompleteQuerySerializer,
    WorkspaceConfigurationReadSerializer,
    WorkspaceConfigurationSerializer,
    WorkspaceConfigurationUpdateSerializer,
    WorkspaceListSerializer,
    WorkspaceReadSerializer,
    workspace_summary,
)
from tenancy.models import EmailNotificationChannel, Workspace, WorkspaceMembership
from tenancy.rbac import Capability, require_workspace_permission


@lru_cache(maxsize=1)
def _timezones() -> tuple[str, ...]:
    return tuple(sorted(available_timezones()))


class TimezoneAutocompleteView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        query = TimezoneAutocompleteQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        term = query.validated_data.get("q", "").casefold()
        matches = [
            timezone_name
            for timezone_name in _timezones()
            if not term or term in timezone_name.casefold()
        ][:20]
        return Response(
            {
                "count": len(matches),
                "results": [
                    {"value": timezone_name, "label": timezone_name}
                    for timezone_name in matches
                ],
            }
        )


class WorkspaceViewSet(viewsets.GenericViewSet):
    permission_classes = [IsAuthenticated]
    lookup_field = "slug"
    http_method_names = ["get", "post", "put", "head", "options"]

    def get_queryset(self):
        if self.request is None or not self.request.user.is_authenticated:
            return Workspace.objects.none()
        memberships = WorkspaceMembership.objects.filter(user=self.request.user)
        queryset = (
            Workspace.objects.filter(
                pk__in=memberships.values("workspace_id")
            )
            .annotate(
                api_monitor_total=Count("monitors", distinct=True),
                api_ready_monitor_count=Count(
                    "monitors",
                    filter=Q(monitors__ready=True),
                    distinct=True,
                ),
                api_up_monitor_count=Count(
                    "monitors",
                    filter=Q(monitors__health=Monitor.Health.UP),
                    distinct=True,
                ),
                api_down_monitor_count=Count(
                    "monitors",
                    filter=Q(monitors__health=Monitor.Health.DOWN),
                    distinct=True,
                ),
                api_unknown_monitor_count=Count(
                    "monitors",
                    filter=Q(monitors__health=Monitor.Health.UNKNOWN),
                    distinct=True,
                ),
                api_active_schedule_count=Count(
                    "monitors",
                    filter=Q(
                        monitors__ready=True,
                        monitors__status=Monitor.Status.ACTIVE,
                    ),
                    distinct=True,
                ),
                api_incident_total=Count("incidents", distinct=True),
                api_open_incident_count=Count(
                    "incidents",
                    filter=Q(
                        incidents__recovered_at__isnull=True,
                        incidents__closed_at__isnull=True,
                    ),
                    distinct=True,
                ),
                api_awaiting_ack_count=Count(
                    "incidents",
                    filter=Q(
                        incidents__acknowledged_at__isnull=True,
                        incidents__closed_at__isnull=True,
                    ),
                    distinct=True,
                ),
                api_member_count=Count("memberships", distinct=True),
                api_enabled_channel_count=Count(
                    "email_channels",
                    filter=Q(email_channels__enabled=True),
                    distinct=True,
                ),
            )
            .prefetch_related(
                Prefetch(
                    "memberships",
                    queryset=memberships,
                    to_attr="api_memberships",
                )
            )
            .distinct()
            .order_by("name", "id")
        )
        if getattr(self, "action", None) in {"retrieve", "create", "update"}:
            queryset = queryset.prefetch_related(
                Prefetch(
                    "memberships",
                    queryset=WorkspaceMembership.objects.select_related("user"),
                    to_attr="api_configuration_members",
                ),
                "monitors",
                "email_channels",
            )
        return queryset

    def get_serializer_class(self):
        if self.action == "create":
            return WorkspaceConfigurationSerializer
        if self.action == "update":
            return WorkspaceConfigurationUpdateSerializer
        if self.action == "retrieve":
            return WorkspaceConfigurationReadSerializer
        if self.action == "list":
            return WorkspaceListSerializer
        return WorkspaceReadSerializer

    def _reload_configuration(self, workspace):
        return self.get_queryset().get(pk=workspace.pk)

    def list(self, request):
        queryset = self.get_queryset()
        page = self.paginate_queryset(queryset)
        serializer = WorkspaceListSerializer(
            page if page is not None else queryset,
            many=True,
            context=self.get_serializer_context(),
        )
        if page is not None:
            return self.get_paginated_response(serializer.data)
        return Response(serializer.data)

    def retrieve(self, request, slug=None):
        workspace = self.get_object()
        require_workspace_permission(
            request.user,
            workspace,
            Capability.MANAGE_WORKSPACE,
        )
        return Response(
            WorkspaceConfigurationReadSerializer(
                workspace,
                context=self.get_serializer_context(),
            ).data
        )

    def create(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        workspace = serializer.save()
        workspace = self._reload_configuration(workspace)
        return Response(
            WorkspaceConfigurationReadSerializer(
                workspace,
                context=self.get_serializer_context(),
            ).data,
            status=status.HTTP_201_CREATED,
        )

    def update(self, request, slug=None):
        workspace = self.get_object()
        require_workspace_permission(
            request.user,
            workspace,
            Capability.MANAGE_WORKSPACE,
        )
        serializer = self.get_serializer(
            workspace,
            data=request.data,
        )
        serializer.is_valid(raise_exception=True)
        workspace = serializer.save()
        workspace = self._reload_configuration(workspace)
        return Response(
            WorkspaceConfigurationReadSerializer(
                workspace,
                context=self.get_serializer_context(),
            ).data
        )

    @action(detail=True, methods=["get"])
    def summary(self, request, slug=None):
        workspace = self.get_object()
        return Response(
            {
                "workspace": WorkspaceReadSerializer(
                    workspace,
                    context=self.get_serializer_context(),
                ).data,
                "summary": workspace_summary(workspace),
            }
        )


class WorkspaceMembershipViewSet(
    WorkspaceAccessMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet,
):
    permission_classes = [IsAuthenticated]
    default_capability = Capability.MANAGE_MEMBERS
    serializer_class = MembershipReadSerializer
    http_method_names = ["get", "head", "options"]

    def get_queryset(self):
        if not hasattr(self, "workspace"):
            return WorkspaceMembership.objects.none()
        queryset = self.workspace.memberships.select_related("user")
        role = self.request.query_params.get("role")
        if role:
            if role not in WorkspaceMembership.Role.values:
                raise ValidationError({"role": "Select a valid role."})
            queryset = queryset.filter(role=role)
        ordering = self.request.query_params.get("ordering")
        ordering_fields = {
            "username": "user__username",
            "-username": "-user__username",
            "role": "role",
            "-role": "-role",
        }
        if ordering:
            if ordering not in ordering_fields:
                raise ValidationError({"ordering": "Select a supported ordering."})
            queryset = queryset.order_by(ordering_fields[ordering])
        return queryset

class EmailChannelViewSet(
    WorkspaceAccessMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet,
):
    permission_classes = [IsAuthenticated]
    default_capability = Capability.MANAGE_CHANNELS
    serializer_class = EmailChannelReadSerializer
    http_method_names = ["get", "head", "options"]

    def get_queryset(self):
        if not hasattr(self, "workspace"):
            return EmailNotificationChannel.objects.none()
        queryset = self.workspace.email_channels.all()
        enabled = self.request.query_params.get("enabled")
        if enabled is not None:
            if enabled.lower() not in {"true", "false"}:
                raise ValidationError({"enabled": "Use true or false."})
            queryset = queryset.filter(enabled=enabled.lower() == "true")
        ordering = self.request.query_params.get("ordering")
        allowed_ordering = {
            "name",
            "-name",
            "recipient",
            "-recipient",
            "updated_at",
            "-updated_at",
        }
        if ordering:
            if ordering not in allowed_ordering:
                raise ValidationError({"ordering": "Select a supported ordering."})
            queryset = queryset.order_by(ordering)
        return queryset
