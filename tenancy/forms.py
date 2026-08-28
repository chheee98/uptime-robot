from django import forms
from django.contrib.auth import get_user_model

from tenancy.models import EmailNotificationChannel, Workspace, WorkspaceMembership


class WorkspaceCreateForm(forms.ModelForm):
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


class WorkspaceSettingsForm(forms.ModelForm):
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


class MembershipAddForm(forms.Form):
    username = forms.CharField(max_length=150)
    role = forms.ChoiceField(choices=WorkspaceMembership.Role.choices)

    def clean_username(self) -> str:
        username = self.cleaned_data["username"]
        if not get_user_model().objects.filter(username=username).exists():
            raise forms.ValidationError("No user has that username.")
        return username

    def get_user(self):
        return get_user_model().objects.get(username=self.cleaned_data["username"])


class MembershipRoleForm(forms.ModelForm):
    class Meta:
        model = WorkspaceMembership
        fields = ("role",)


class EmailNotificationChannelForm(forms.ModelForm):
    class Meta:
        model = EmailNotificationChannel
        fields = ("name", "recipient", "enabled")
