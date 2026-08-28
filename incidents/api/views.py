from django.db.models import Q
from rest_framework import mixins, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from incidents.api.serializers import (
    IncidentAcknowledgeResultSerializer,
    IncidentDetailSerializer,
    IncidentListSerializer,
    NotificationDeliverySerializer,
)
from incidents.models import Incident, NotificationDelivery
from incidents.services import acknowledge_incident
from tenancy.api.permissions import WorkspaceAccessMixin
from tenancy.rbac import Capability


class IncidentViewSet(
    WorkspaceAccessMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet,
):
    permission_classes = [IsAuthenticated]
    default_capability = Capability.VIEW
    capability_by_action = {"acknowledge": Capability.ACKNOWLEDGE_INCIDENTS}
    http_method_names = ["get", "post", "head", "options"]

    def get_queryset(self):
        if not hasattr(self, "workspace"):
            return Incident.objects.none()
        queryset = self.workspace.incidents.select_related(
            "monitor",
            "trigger_check",
            "acknowledged_by",
        )
        if self.action in {"retrieve", "acknowledge"}:
            queryset = queryset.prefetch_related("deliveries")

        monitor_id = self.request.query_params.get("monitor_id")
        if monitor_id:
            if not monitor_id.isdecimal():
                raise ValidationError({"monitor_id": "Enter a numeric monitor ID."})
            queryset = queryset.filter(monitor_id=int(monitor_id))

        state = self.request.query_params.get("state")
        if state:
            if state not in Incident.State.values:
                raise ValidationError({"state": "Select a valid incident state."})
            state_filters = {
                Incident.State.OPEN: Q(
                    closed_at__isnull=True,
                    recovered_at__isnull=True,
                    acknowledged_at__isnull=True,
                ),
                Incident.State.ACKNOWLEDGED: Q(
                    closed_at__isnull=True,
                    acknowledged_at__isnull=False,
                ),
                Incident.State.RECOVERED_AWAITING_ACKNOWLEDGMENT: Q(
                    closed_at__isnull=True,
                    recovered_at__isnull=False,
                    acknowledged_at__isnull=True,
                ),
                Incident.State.CLOSED: Q(closed_at__isnull=False),
            }
            queryset = queryset.filter(state_filters[state])

        ordering = self.request.query_params.get("ordering")
        allowed_ordering = {"opened_at", "-opened_at", "updated_at", "-updated_at"}
        if ordering:
            if ordering not in allowed_ordering:
                raise ValidationError({"ordering": "Select a supported ordering."})
            queryset = queryset.order_by(ordering)
        return queryset

    def get_serializer_class(self):
        if self.action == "list":
            return IncidentListSerializer
        if self.action == "deliveries":
            return NotificationDeliverySerializer
        if self.action == "acknowledge":
            return IncidentAcknowledgeResultSerializer
        return IncidentDetailSerializer

    @action(detail=True, methods=["get"])
    def deliveries(self, request, *args, **kwargs):
        incident = self.get_object()
        queryset = incident.deliveries.all()
        message_kind = request.query_params.get("message_kind")
        if message_kind:
            if message_kind not in NotificationDelivery.MessageKind.values:
                raise ValidationError(
                    {"message_kind": "Select a valid message kind."}
                )
            queryset = queryset.filter(message_kind=message_kind)
        delivery_state = request.query_params.get("state")
        if delivery_state:
            if delivery_state not in NotificationDelivery.State.values:
                raise ValidationError({"state": "Select a valid delivery state."})
            queryset = queryset.filter(state=delivery_state)
        ordering = request.query_params.get("ordering")
        allowed_ordering = {"created_at", "-created_at", "sent_at", "-sent_at"}
        if ordering:
            if ordering not in allowed_ordering:
                raise ValidationError({"ordering": "Select a supported ordering."})
            queryset = queryset.order_by(ordering)
        page = self.paginate_queryset(queryset)
        serializer = NotificationDeliverySerializer(
            page if page is not None else queryset,
            many=True,
        )
        if page is not None:
            return self.get_paginated_response(serializer.data)
        return Response(serializer.data)

    @action(detail=True, methods=["post"])
    def acknowledge(self, request, *args, **kwargs):
        incident = self.get_object()
        incident, changed = acknowledge_incident(
            actor=request.user,
            workspace=self.workspace,
            incident=incident,
        )
        incident = self.get_queryset().get(pk=incident.pk)
        return Response(
            {
                "changed": changed,
                "incident": IncidentDetailSerializer(
                    incident,
                    context=self.get_serializer_context(),
                ).data,
            }
        )
