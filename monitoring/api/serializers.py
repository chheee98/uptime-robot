from rest_framework import serializers

from monitoring.models import Monitor, MonitorCheck


class MonitorReadSerializer(serializers.ModelSerializer):
    effective_cron_expression = serializers.CharField(read_only=True)
    effective_timeout_seconds = serializers.IntegerField(read_only=True)
    effective_failure_threshold = serializers.IntegerField(read_only=True)

    class Meta:
        model = Monitor
        fields = (
            "id",
            "name",
            "url",
            "ready",
            "schedule_mode",
            "status",
            "health",
            "cron_expression",
            "effective_cron_expression",
            "starts_at",
            "ends_at",
            "max_checks",
            "completed_checks",
            "next_check_at",
            "timeout_seconds",
            "effective_timeout_seconds",
            "failure_threshold",
            "effective_failure_threshold",
            "expected_status_min",
            "expected_status_max",
            "last_check_at",
            "consecutive_failures",
            "created_at",
            "updated_at",
        )
        read_only_fields = fields


class MonitorCheckSerializer(serializers.ModelSerializer):
    outcome = serializers.SerializerMethodField()

    class Meta:
        model = MonitorCheck
        fields = (
            "id",
            "execution_mode",
            "scheduled_for",
            "checked_at",
            "outcome",
            "success",
            "status_code",
            "latency_ms",
            "failure_reason",
            "created_at",
        )
        read_only_fields = fields

    def get_outcome(self, check) -> str:
        return "up" if check.success else "down"


class MonitoringActionResultSerializer(serializers.Serializer):
    affected_count = serializers.IntegerField(min_value=0)
