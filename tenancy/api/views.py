from django.db import IntegrityError
from django.db.models import Count, Prefetch, Q
from django.shortcuts import get_object_or_404
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from monitoring.models import Monitor
from tenancy.api.permissions import WorkspaceAccessMixin
from tenancy.api.serializers import (
    EmailChannelReadSerializer,
    EmailChannelWriteSerializer,
    MembershipCreateSerializer,
    MembershipReadSerializer,
    MembershipUpdateSerializer,
    WorkspaceCreateSerializer,
    WorkspaceReadSerializer,
    WorkspaceUpdateSerializer,
)
from tenancy.models import EmailNotificationChannel, Workspace, WorkspaceMembership
from tenancy.rbac import Capability, require_workspace_permission
from tenancy.services import (
    add_workspace_member,
    change_membership_role,
    create_email_channel,
    create_workspace,
    remove_email_channel,
    remove_workspace_member,
    update_email_channel,
    update_workspace,
)


class WorkspaceViewSet(viewsets.GenericViewSet):
    permission_classes = [IsAuthenticated]
    lookup_field = "slug"
    http_method_names = ["get", "post", "put", "patch", "head", "options"]

    def get_queryset(self):
        if self.request is None or not self.request.user.is_authenticated:
            return Workspace.objects.none()
        memberships = WorkspaceMembership.objects.filter(user=self.request.user)
        return (
            Workspace.objects.filter(memberships__user=self.request.user)
            .prefetch_related(
                Prefetch(
                    "memberships",
                    queryset=memberships,
                    to_attr="api_memberships",
                )
            )
            .distinct()
        )

    def get_serializer_class(self):
        if self.action == "create":
            return WorkspaceCreateSerializer
        if self.action in {"update", "partial_update"}:
            return WorkspaceUpdateSerializer
        return WorkspaceReadSerializer

    def list(self, request):
        queryset = self.get_queryset()
        page = self.paginate_queryset(queryset)
        serializer = WorkspaceReadSerializer(
            page if page is not None else queryset,
            many=True,
            context=self.get_serializer_context(),
        )
        if page is not None:
            return self.get_paginated_response(serializer.data)
        return Response(serializer.data)

    def retrieve(self, request, slug=None):
        workspace = self.get_object()
        return Response(
            WorkspaceReadSerializer(
                workspace,
                context=self.get_serializer_context(),
            ).data
        )

    def create(self, request):
        serializer = WorkspaceCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        workspace = create_workspace(
            creator=request.user,
            **serializer.validated_data,
        )
        workspace.api_memberships = list(
            workspace.memberships.filter(user=request.user)
        )
        return Response(
            WorkspaceReadSerializer(
                workspace,
                context=self.get_serializer_context(),
            ).data,
            status=status.HTTP_201_CREATED,
        )

    def _update(self, request, partial):
        workspace = self.get_object()
        require_workspace_permission(
            request.user,
            workspace,
            Capability.MANAGE_WORKSPACE,
        )
        serializer = WorkspaceUpdateSerializer(
            workspace,
            data=request.data,
            partial=partial,
        )
        serializer.is_valid(raise_exception=True)
        workspace = update_workspace(
            actor=request.user,
            workspace=workspace,
            **serializer.validated_data,
        )
        workspace.api_memberships = list(
            workspace.memberships.filter(user=request.user)
        )
        return Response(
            WorkspaceReadSerializer(
                workspace,
                context=self.get_serializer_context(),
            ).data
        )

    def update(self, request, slug=None):
        return self._update(request, partial=False)

    def partial_update(self, request, slug=None):
        return self._update(request, partial=True)

    @action(detail=True, methods=["get"])
    def summary(self, request, slug=None):
        workspace = self.get_object()
        monitor_summary = workspace.monitors.aggregate(
            total=Count("id"),
            ready_urls=Count("id", filter=Q(ready=True)),
            up=Count("id", filter=Q(health=Monitor.Health.UP)),
            down=Count("id", filter=Q(health=Monitor.Health.DOWN)),
            active_schedules=Count(
                "id",
                filter=Q(ready=True, status=Monitor.Status.ACTIVE),
            ),
        )
        incident_summary = workspace.incidents.aggregate(
            total=Count("id"),
            active=Count("id", filter=Q(recovered_at__isnull=True)),
            awaiting_acknowledgment=Count(
                "id",
                filter=Q(acknowledged_at__isnull=True, closed_at__isnull=True),
            ),
        )
        return Response(
            {
                "workspace": WorkspaceReadSerializer(
                    workspace,
                    context=self.get_serializer_context(),
                ).data,
                "monitors": monitor_summary,
                "incidents": incident_summary,
            }
        )


class WorkspaceMembershipViewSet(
    WorkspaceAccessMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.CreateModelMixin,
    mixins.UpdateModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    permission_classes = [IsAuthenticated]
    default_capability = Capability.MANAGE_MEMBERS
    http_method_names = ["get", "post", "put", "patch", "delete", "head", "options"]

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

    def get_serializer_class(self):
        if self.action == "create":
            return MembershipCreateSerializer
        if self.action in {"update", "partial_update"}:
            return MembershipUpdateSerializer
        return MembershipReadSerializer

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            membership = add_workspace_member(
                actor=request.user,
                workspace=self.workspace,
                user=serializer.user,
                role=serializer.validated_data["role"],
            )
        except IntegrityError as exc:
            raise ValidationError(
                {"username": "That user already belongs to this workspace."}
            ) from exc
        return Response(
            MembershipReadSerializer(membership).data,
            status=status.HTTP_201_CREATED,
        )

    def _update(self, request, partial):
        membership = self.get_object()
        serializer = self.get_serializer(
            membership,
            data=request.data,
            partial=partial,
        )
        serializer.is_valid(raise_exception=True)
        membership = change_membership_role(
            actor=request.user,
            workspace=self.workspace,
            membership=membership,
            role=serializer.validated_data["role"],
        )
        return Response(MembershipReadSerializer(membership).data)

    def update(self, request, *args, **kwargs):
        return self._update(request, partial=False)

    def partial_update(self, request, *args, **kwargs):
        return self._update(request, partial=True)

    def destroy(self, request, *args, **kwargs):
        membership = self.get_object()
        remove_workspace_member(
            actor=request.user,
            workspace=self.workspace,
            membership=membership,
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class EmailChannelViewSet(
    WorkspaceAccessMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.CreateModelMixin,
    mixins.UpdateModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    permission_classes = [IsAuthenticated]
    default_capability = Capability.MANAGE_CHANNELS
    http_method_names = ["get", "post", "put", "patch", "delete", "head", "options"]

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

    def get_serializer_class(self):
        if self.action in {"create", "update", "partial_update"}:
            return EmailChannelWriteSerializer
        return EmailChannelReadSerializer

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        channel = create_email_channel(
            actor=request.user,
            workspace=self.workspace,
            **serializer.validated_data,
        )
        return Response(
            EmailChannelReadSerializer(channel).data,
            status=status.HTTP_201_CREATED,
        )

    def _update(self, request, partial):
        channel = self.get_object()
        serializer = self.get_serializer(
            channel,
            data=request.data,
            partial=partial,
        )
        serializer.is_valid(raise_exception=True)
        channel = update_email_channel(
            actor=request.user,
            workspace=self.workspace,
            channel=channel,
            **serializer.validated_data,
        )
        return Response(EmailChannelReadSerializer(channel).data)

    def update(self, request, *args, **kwargs):
        return self._update(request, partial=False)

    def partial_update(self, request, *args, **kwargs):
        return self._update(request, partial=True)

    def destroy(self, request, *args, **kwargs):
        channel = self.get_object()
        remove_email_channel(
            actor=request.user,
            workspace=self.workspace,
            channel=channel,
        )
        return Response(status=status.HTTP_204_NO_CONTENT)
