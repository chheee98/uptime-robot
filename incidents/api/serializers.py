from rest_framework import serializers

from accounts.api.serializers import UserSerializer
from incidents.models import Incident, NotificationDelivery
from monitoring.models import Monitor
from tenancy.rbac import Capability, role_allows


class IncidentMonitorSerializer(serializers.ModelSerializer):
    class Meta:
        model = Monitor
        fields = ("id", "name", "url", "health")
        read_only_fields = fields


class NotificationDeliverySerializer(serializers.ModelSerializer):
    class Meta:
        model = NotificationDelivery
        fields = (
            "id",
            "channel_name",
            "recipient",
            "message_kind",
            "state",
            "attempt_count",
            "last_attempt_at",
            "sent_at",
            "created_at",
            "updated_at",
        )
        read_only_fields = fields


class IncidentListSerializer(serializers.ModelSerializer):
    monitor = IncidentMonitorSerializer(read_only=True)
    state = serializers.CharField(read_only=True)
    state_display = serializers.CharField(source="get_state_display", read_only=True)
    acknowledged_by = UserSerializer(read_only=True)

    class Meta:
        model = Incident
        fields = (
            "id",
            "monitor",
            "state",
            "state_display",
            "opened_at",
            "acknowledged_at",
            "acknowledged_by",
            "recovered_at",
            "closed_at",
            "auto_close_due_at",
            "auto_closed_at",
            "failure_summary",
            "created_at",
            "updated_at",
        )
        read_only_fields = fields


class IncidentDetailSerializer(IncidentListSerializer):
    trigger_check_id = serializers.IntegerField(read_only=True, allow_null=True)
    deliveries = NotificationDeliverySerializer(many=True, read_only=True)
    can_acknowledge = serializers.SerializerMethodField()

    class Meta(IncidentListSerializer.Meta):
        fields = IncidentListSerializer.Meta.fields + (
            "trigger_check_id",
            "deliveries",
            "can_acknowledge",
        )

    def get_can_acknowledge(self, incident) -> bool:
        membership = self.context.get("workspace_membership")
        return bool(
            membership
            and role_allows(membership.role, Capability.ACKNOWLEDGE_INCIDENTS)
            and incident.closed_at is None
            and incident.acknowledged_at is None
        )


class IncidentAcknowledgeResultSerializer(serializers.Serializer):
    changed = serializers.BooleanField()
    incident = IncidentDetailSerializer()
