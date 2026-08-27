from django import forms

from monitoring.models import Monitor


class MonitorForm(forms.ModelForm):
    class Meta:
        model = Monitor
        fields = (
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
        widgets = {
            "starts_at": forms.DateTimeInput(attrs={"type": "datetime-local"}),
            "ends_at": forms.DateTimeInput(attrs={"type": "datetime-local"}),
        }

    def __init__(self, *args, workspace=None, **kwargs):
        super().__init__(*args, **kwargs)
        if workspace is not None:
            self.instance.workspace = workspace

    def clean(self):
        cleaned_data = super().clean()
        if cleaned_data.get("schedule_mode") == Monitor.ScheduleMode.MANUAL:
            cleaned_data["cron_expression"] = ""
            cleaned_data["starts_at"] = None
            cleaned_data["ends_at"] = None
            cleaned_data["max_checks"] = None
        return cleaned_data

    def save(self, commit=True):
        monitor = super().save(commit=False)
        if not monitor.ready and monitor.status == Monitor.Status.ACTIVE:
            monitor.status = Monitor.Status.PAUSED
            monitor.next_check_at = None
        if commit:
            monitor.save()
            self.save_m2m()
        return monitor
