from django.contrib.auth import get_user_model
from django.db import transaction
from rest_framework import serializers

from accounts.api.serializers import UserSerializer
from monitoring.api.serializers import MonitorReadSerializer
from monitoring.models import Monitor
from monitoring.services import create_monitor, remove_monitor, update_monitor
from tenancy.models import EmailNotificationChannel, Workspace, WorkspaceMembership
from tenancy.rbac import Capability, role_allows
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


def workspace_summary(workspace) -> dict:
    return {
        "monitors": {
            "total": workspace.api_monitor_total,
            "ready": workspace.api_ready_monitor_count,
            "up": workspace.api_up_monitor_count,
            "down": workspace.api_down_monitor_count,
            "unknown": workspace.api_unknown_monitor_count,
            "active_schedules": workspace.api_active_schedule_count,
        },
        "incidents": {
            "total": workspace.api_incident_total,
            "open": workspace.api_open_incident_count,
            "awaiting_acknowledgment": workspace.api_awaiting_ack_count,
        },
        "member_count": workspace.api_member_count,
        "enabled_email_channel_count": workspace.api_enabled_channel_count,
    }


class WorkspaceListSerializer(WorkspaceReadSerializer):
    summary = serializers.SerializerMethodField()

    class Meta(WorkspaceReadSerializer.Meta):
        fields = WorkspaceReadSerializer.Meta.fields + ("summary",)
        read_only_fields = fields

    def get_summary(self, workspace) -> dict:
        return workspace_summary(workspace)


class MembershipReadSerializer(serializers.ModelSerializer):
    user = UserSerializer(read_only=True)
    username = serializers.CharField(source="user.username", read_only=True)

    class Meta:
        model = WorkspaceMembership
        fields = ("id", "username", "user", "role", "created_at", "updated_at")
        read_only_fields = fields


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


class NestedMonitorWriteSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(required=False)
    delete = serializers.BooleanField(required=False, default=False, write_only=True)

    class Meta:
        model = Monitor
        fields = (
            "id",
            "delete",
            "ready",
            "name",
            "url",
            "schedule_mode",
            "cron_expression",
            "starts_at",
            "ends_at",
            "max_checks",
            "timeout_seconds",
            "failure_threshold",
            "expected_status_min",
            "expected_status_max",
        )
        extra_kwargs = {
            field: {"required": False}
            for field in (
                "ready",
                "name",
                "url",
                "schedule_mode",
                "cron_expression",
                "starts_at",
                "ends_at",
                "max_checks",
                "timeout_seconds",
                "failure_threshold",
                "expected_status_min",
                "expected_status_max",
            )
        }

    def validate(self, attrs):
        if attrs.get("delete"):
            if not attrs.get("id"):
                raise serializers.ValidationError(
                    {"id": "An existing monitor ID is required for deletion."}
                )
            return attrs
        required = {
            "ready",
            "name",
            "url",
            "schedule_mode",
            "cron_expression",
            "starts_at",
            "ends_at",
            "max_checks",
            "timeout_seconds",
            "failure_threshold",
            "expected_status_min",
            "expected_status_max",
        }
        missing = sorted(required - set(attrs))
        if missing:
            raise serializers.ValidationError(
                {field: "This field is required." for field in missing}
            )
        return attrs


class NestedMembershipWriteSerializer(serializers.Serializer):
    id = serializers.IntegerField(required=False)
    delete = serializers.BooleanField(required=False, default=False, write_only=True)
    username = serializers.CharField(required=False, max_length=150)
    role = serializers.ChoiceField(
        required=False,
        choices=WorkspaceMembership.Role.choices,
    )

    def validate(self, attrs):
        if attrs.get("delete"):
            if not attrs.get("id"):
                raise serializers.ValidationError(
                    {"id": "An existing membership ID is required for deletion."}
                )
            return attrs
        errors = {}
        for field in ("username", "role"):
            if field not in attrs:
                errors[field] = "This field is required."
        if errors:
            raise serializers.ValidationError(errors)
        return attrs


class NestedEmailChannelWriteSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(required=False)
    delete = serializers.BooleanField(required=False, default=False, write_only=True)

    class Meta:
        model = EmailNotificationChannel
        fields = ("id", "delete", "name", "recipient", "enabled")
        extra_kwargs = {
            "name": {"required": False},
            "recipient": {"required": False},
            "enabled": {"required": False},
        }

    def validate(self, attrs):
        if attrs.get("delete"):
            if not attrs.get("id"):
                raise serializers.ValidationError(
                    {"id": "An existing email channel ID is required for deletion."}
                )
            return attrs
        errors = {}
        for field in ("name", "recipient", "enabled"):
            if field not in attrs:
                errors[field] = "This field is required."
        if errors:
            raise serializers.ValidationError(errors)
        return attrs


class WorkspaceConfigurationReadSerializer(WorkspaceListSerializer):
    monitors = MonitorReadSerializer(many=True, read_only=True)
    members = MembershipReadSerializer(
        source="api_configuration_members",
        many=True,
        read_only=True,
    )
    email_channels = EmailChannelReadSerializer(many=True, read_only=True)

    class Meta(WorkspaceListSerializer.Meta):
        fields = WorkspaceListSerializer.Meta.fields + (
            "monitors",
            "members",
            "email_channels",
        )
        read_only_fields = fields


class WorkspaceConfigurationSerializer(serializers.ModelSerializer):
    monitors = NestedMonitorWriteSerializer(many=True, required=False)
    members = NestedMembershipWriteSerializer(many=True, required=False)
    email_channels = NestedEmailChannelWriteSerializer(many=True, required=False)

    workspace_fields = (
        "name",
        "timezone",
        "default_cron_expression",
        "default_request_timeout_seconds",
        "default_failure_threshold",
        "incident_auto_close_minutes",
    )
    nested_fields = ("monitors", "members", "email_channels")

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
            "monitors",
            "members",
            "email_channels",
        )
        extra_kwargs = {"slug": {"required": False, "allow_blank": True}}

    def _nested_error(self, field, index, detail):
        errors = [{} for _ in self.initial_data.get(field, [])]
        errors[index] = detail
        raise serializers.ValidationError({field: errors})

    def _validate_nested_ids(self, field, items, existing):
        seen = set()
        for index, item in enumerate(items):
            item_id = item.get("id")
            if item_id is None:
                if item.get("delete"):
                    self._nested_error(
                        field,
                        index,
                        {"id": "An existing row ID is required for deletion."},
                    )
                continue
            if item_id in seen:
                self._nested_error(
                    field,
                    index,
                    {"id": "Each row ID may appear only once."},
                )
            if item_id not in existing:
                self._nested_error(
                    field,
                    index,
                    {"id": "This row does not belong to the workspace."},
                )
            seen.add(item_id)
        missing = set(existing) - seen
        if missing:
            raise serializers.ValidationError(
                {
                    field: (
                        "Include every existing row in a full update. Use "
                        "delete=true to remove one."
                    )
                }
            )

    def validate(self, attrs):
        attrs = super().validate(attrs)
        creating = self.instance is None
        if not creating:
            missing = [field for field in self.nested_fields if field not in attrs]
            if missing:
                raise serializers.ValidationError(
                    {field: "This field is required for a full update." for field in missing}
                )

        members = attrs.get("members", [])
        usernames = {}
        user_model = get_user_model()
        users_by_username = {
            user.username: user
            for user in user_model.objects.filter(
                username__in=[
                    item.get("username")
                    for item in members
                    if not item.get("delete") and item.get("username")
                ]
            )
        }
        for index, item in enumerate(members):
            if item.get("delete"):
                continue
            username = item["username"]
            if username in usernames:
                self._nested_error(
                    "members",
                    index,
                    {"username": "Each user may appear only once."},
                )
            usernames[username] = index
            if username not in users_by_username:
                self._nested_error(
                    "members",
                    index,
                    {"username": "No user has that username."},
                )
        self.users_by_username = users_by_username

        recipients = {}
        for index, item in enumerate(attrs.get("email_channels", [])):
            if item.get("delete"):
                continue
            recipient = item["recipient"]
            if recipient in recipients:
                self._nested_error(
                    "email_channels",
                    index,
                    {"recipient": "Each recipient may appear only once."},
                )
            recipients[recipient] = index

        if creating:
            creator = self.context["request"].user
            creator_item = next(
                (item for item in members if item.get("username") == creator.username),
                None,
            )
            if creator_item and creator_item["role"] != WorkspaceMembership.Role.OWNER:
                raise serializers.ValidationError(
                    {"members": "The workspace creator must remain an Owner."}
                )
            for field in self.nested_fields:
                for index, item in enumerate(attrs.get(field, [])):
                    if item.get("id") is not None:
                        self._nested_error(
                            field,
                            index,
                            {"id": "IDs are not accepted when creating a workspace."},
                        )
                    if item.get("delete"):
                        self._nested_error(
                            field,
                            index,
                            {"delete": "New rows cannot be marked for deletion."},
                        )
            return attrs

        existing_members = {
            item.pk: item
            for item in self.instance.memberships.select_related("user").all()
        }
        existing_channels = {
            item.pk: item for item in self.instance.email_channels.all()
        }
        existing_monitors = {item.pk: item for item in self.instance.monitors.all()}
        self._validate_nested_ids("members", members, existing_members)
        self._validate_nested_ids(
            "email_channels",
            attrs.get("email_channels", []),
            existing_channels,
        )
        self._validate_nested_ids(
            "monitors",
            attrs.get("monitors", []),
            existing_monitors,
        )

        owner_count = 0
        for index, item in enumerate(members):
            if item.get("delete"):
                continue
            if item.get("id"):
                membership = existing_members[item["id"]]
                if membership.user.username != item["username"]:
                    self._nested_error(
                        "members",
                        index,
                        {"username": "Use a new row to add a different user."},
                    )
            elif self.instance.memberships.filter(
                user=users_by_username[item["username"]]
            ).exists():
                self._nested_error(
                    "members",
                    index,
                    {"username": "Use the existing membership ID for this user."},
                )
            if item["role"] == WorkspaceMembership.Role.OWNER:
                owner_count += 1
        if owner_count == 0:
            raise serializers.ValidationError(
                {"members": "A workspace must always have at least one Owner."}
            )
        return attrs

    @transaction.atomic
    def create(self, validated_data):
        monitors = validated_data.pop("monitors", [])
        members = validated_data.pop("members", [])
        channels = validated_data.pop("email_channels", [])
        creator = self.context["request"].user
        workspace = create_workspace(creator=creator, **validated_data)
        for item in members:
            if item["username"] == creator.username:
                continue
            add_workspace_member(
                actor=creator,
                workspace=workspace,
                user=self.users_by_username[item["username"]],
                role=item["role"],
            )
        for item in channels:
            item.pop("delete", None)
            create_email_channel(actor=creator, workspace=workspace, **item)
        for item in monitors:
            item.pop("delete", None)
            create_monitor(actor=creator, workspace=workspace, **item)
        return workspace

    @transaction.atomic
    def update(self, workspace, validated_data):
        monitors = validated_data.pop("monitors")
        members = validated_data.pop("members")
        channels = validated_data.pop("email_channels")
        actor = self.context["request"].user
        workspace = update_workspace(
            actor=actor,
            workspace=workspace,
            **validated_data,
        )

        current_monitors = {item.pk: item for item in workspace.monitors.all()}
        for item in monitors:
            item_id = item.pop("id", None)
            delete = item.pop("delete", False)
            if delete:
                remove_monitor(
                    actor=actor,
                    workspace=workspace,
                    monitor=current_monitors[item_id],
                )
            elif item_id:
                update_monitor(
                    actor=actor,
                    workspace=workspace,
                    monitor=current_monitors[item_id],
                    **item,
                )
            else:
                create_monitor(actor=actor, workspace=workspace, **item)

        current_channels = {item.pk: item for item in workspace.email_channels.all()}
        for item in channels:
            item_id = item.pop("id", None)
            if item.pop("delete", False):
                remove_email_channel(
                    actor=actor,
                    workspace=workspace,
                    channel=current_channels[item_id],
                )
            elif item_id:
                update_email_channel(
                    actor=actor,
                    workspace=workspace,
                    channel=current_channels[item_id],
                    **item,
                )
            else:
                create_email_channel(actor=actor, workspace=workspace, **item)

        current_members = {
            item.pk: item
            for item in workspace.memberships.select_related("user").all()
        }
        owner_items = [
            item
            for item in members
            if not item.get("delete")
            and item.get("role") == WorkspaceMembership.Role.OWNER
        ]
        other_items = [item for item in members if item not in owner_items]
        for item in (*owner_items, *other_items):
            item_id = item.get("id")
            if item.get("delete"):
                continue
            if item_id:
                membership = current_members[item_id]
                if membership.role != item["role"]:
                    change_membership_role(
                        actor=actor,
                        workspace=workspace,
                        membership=membership,
                        role=item["role"],
                    )
            else:
                add_workspace_member(
                    actor=actor,
                    workspace=workspace,
                    user=self.users_by_username[item["username"]],
                    role=item["role"],
                )
        delete_items = [item for item in members if item.get("delete")]
        delete_items.sort(
            key=lambda item: current_members[item["id"]].user_id == actor.pk
        )
        for item in delete_items:
            remove_workspace_member(
                actor=actor,
                workspace=workspace,
                membership=current_members[item["id"]],
            )
        return workspace


class WorkspaceConfigurationUpdateSerializer(WorkspaceConfigurationSerializer):
    slug = serializers.CharField(read_only=True)
    monitors = NestedMonitorWriteSerializer(many=True, required=True)
    members = NestedMembershipWriteSerializer(many=True, required=True)
    email_channels = NestedEmailChannelWriteSerializer(many=True, required=True)

    class Meta(WorkspaceConfigurationSerializer.Meta):
        extra_kwargs = {
            field: {"required": True}
            for field in WorkspaceConfigurationSerializer.workspace_fields
        }


class TimezoneAutocompleteQuerySerializer(serializers.Serializer):
    q = serializers.CharField(
        required=False,
        allow_blank=True,
        max_length=64,
        trim_whitespace=True,
    )
