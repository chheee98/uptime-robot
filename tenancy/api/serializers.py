from django.contrib.auth import get_user_model
from rest_framework import serializers

from accounts.api.serializers import UserSerializer
from tenancy.models import EmailNotificationChannel, Workspace, WorkspaceMembership
from tenancy.rbac import Capability, role_allows


class WorkspaceReadSerializer(serializers.ModelSerializer):
    role = serializers.SerializerMethodField()
    capabilities = serializers.SerializerMethodField()

    class Meta:
        model = Workspace
        fields = (
            "id",
            "name",
            "slug",
            "timezone",
            "default_cron_expression",
            "default_request_timeout_seconds",
            "default_failure_threshold",
            "incident_auto_close_minutes",
            "role",
            "capabilities",
            "created_at",
            "updated_at",
        )
        read_only_fields = fields

    def _membership(self, workspace):
        memberships = getattr(workspace, "api_memberships", None)
        if memberships is not None:
            return memberships[0] if memberships else None
        request = self.context.get("request")
        if request is None or not request.user.is_authenticated:
            return None
        return workspace.memberships.filter(user=request.user).first()

    def get_role(self, workspace):
        membership = self._membership(workspace)
        return membership.role if membership else None

    def get_capabilities(self, workspace) -> list[str]:
        membership = self._membership(workspace)
        if membership is None:
            return []
        return [
            capability.value
            for capability in Capability
            if role_allows(membership.role, capability)
        ]


class WorkspaceCreateSerializer(serializers.ModelSerializer):
    class Meta:
        model = Workspace
        fields = (
            "name",
            "slug",
            "timezone",
            "default_cron_expression",
            "default_request_timeout_seconds",
            "default_failure_threshold",
            "incident_auto_close_minutes",
        )
        extra_kwargs = {"slug": {"required": False, "allow_blank": True}}


class WorkspaceUpdateSerializer(serializers.ModelSerializer):
    class Meta:
        model = Workspace
        fields = (
            "name",
            "timezone",
            "default_cron_expression",
            "default_request_timeout_seconds",
            "default_failure_threshold",
            "incident_auto_close_minutes",
        )


class MembershipReadSerializer(serializers.ModelSerializer):
    user = UserSerializer(read_only=True)

    class Meta:
        model = WorkspaceMembership
        fields = ("id", "user", "role", "created_at", "updated_at")
        read_only_fields = fields


class MembershipCreateSerializer(serializers.Serializer):
    username = serializers.CharField(max_length=150)
    role = serializers.ChoiceField(choices=WorkspaceMembership.Role.choices)

    def validate_username(self, username):
        user_model = get_user_model()
        try:
            user = user_model.objects.get(username=username)
        except user_model.DoesNotExist as exc:
            raise serializers.ValidationError("No user has that username.") from exc
        workspace = self.context["workspace"]
        if WorkspaceMembership.objects.filter(workspace=workspace, user=user).exists():
            raise serializers.ValidationError(
                "That user already belongs to this workspace."
            )
        self.user = user
        return username


class MembershipUpdateSerializer(serializers.Serializer):
    role = serializers.ChoiceField(choices=WorkspaceMembership.Role.choices)


class EmailChannelReadSerializer(serializers.ModelSerializer):
    class Meta:
        model = EmailNotificationChannel
        fields = (
            "id",
            "name",
            "recipient",
            "enabled",
            "created_at",
            "updated_at",
        )
        read_only_fields = fields


class EmailChannelWriteSerializer(serializers.ModelSerializer):
    class Meta:
        model = EmailNotificationChannel
        fields = ("name", "recipient", "enabled")

    def validate_recipient(self, recipient):
        workspace = self.context["workspace"]
        channels = EmailNotificationChannel.objects.filter(
            workspace=workspace,
            recipient=recipient,
        )
        if self.instance is not None:
            channels = channels.exclude(pk=self.instance.pk)
        if channels.exists():
            raise serializers.ValidationError(
                "That recipient already belongs to this workspace."
            )
        return recipient
