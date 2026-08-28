from dataclasses import dataclass
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.urls import reverse

from incidents.models import NotificationDelivery


@dataclass(frozen=True, slots=True)
class RenderedNotification:
    subject: str
    text_body: str
    html_body: str


def notification_message_id(
    *,
    incident_id: int,
    message_kind: str,
    channel_id: int,
) -> str:
    domain = urlsplit(settings.APP_BASE_URL).hostname or "uptime-robot.local"
    return (
        f"<uptime-robot.incident-{incident_id}.{message_kind}."
        f"channel-{channel_id}@{domain}>"
    )


def _local_timestamp(value, timezone_name: str) -> str:
    return value.astimezone(ZoneInfo(timezone_name)).isoformat(timespec="seconds")


def _format_duration(start, end) -> str:
    total_seconds = max(0, int((end - start).total_seconds()))
    if total_seconds < 1:
        return "less than 1 second"

    units = (
        ("day", 86_400),
        ("hour", 3_600),
        ("minute", 60),
        ("second", 1),
    )
    parts = []
    remainder = total_seconds
    for label, unit_seconds in units:
        value, remainder = divmod(remainder, unit_seconds)
        if value:
            suffix = "" if value == 1 else "s"
            parts.append(f"{value} {label}{suffix}")
        if len(parts) == 2:
            break
    return " ".join(parts)


def _first_observed_failure_at(incident):
    trigger_at = (
        incident.trigger_check.checked_at
        if incident.trigger_check_id
        else incident.opened_at
    )
    checks = incident.monitor.checks.filter(checked_at__lte=trigger_at)
    previous_success_at = (
        checks.filter(success=True, checked_at__lt=trigger_at)
        .order_by("-checked_at", "-id")
        .values_list("checked_at", flat=True)
        .first()
    )
    failures = checks.filter(success=False)
    if previous_success_at is not None:
        failures = failures.filter(checked_at__gt=previous_success_at)
    return (
        failures.order_by("checked_at", "id")
        .values_list("checked_at", flat=True)
        .first()
        or incident.opened_at
    )


def render_notification(delivery: NotificationDelivery) -> RenderedNotification:
    incident = delivery.incident
    workspace = delivery.workspace
    incident_url = (
        settings.APP_BASE_URL.rstrip("/")
        + reverse(
            "incidents:detail",
            kwargs={
                "workspace_slug": workspace.slug,
                "incident_id": incident.pk,
            },
        )
    )
    recovered_at = incident.recovered_at
    first_failure_at = (
        _first_observed_failure_at(incident) if recovered_at is not None else None
    )
    context = {
        "delivery": delivery,
        "incident": incident,
        "monitor": incident.monitor,
        "workspace": workspace,
        "incident_url": incident_url,
        "opened_at_local": _local_timestamp(incident.opened_at, workspace.timezone),
        "recovered_at_local": (
            _local_timestamp(recovered_at, workspace.timezone)
            if recovered_at
            else None
        ),
        "first_failure_at_local": (
            _local_timestamp(first_failure_at, workspace.timezone)
            if first_failure_at
            else None
        ),
        "detected_downtime": (
            _format_duration(first_failure_at, recovered_at)
            if first_failure_at and recovered_at
            else None
        ),
    }
    if delivery.message_kind == NotificationDelivery.MessageKind.OPENED:
        subject = f"[DOWN] {workspace.name}: {incident.monitor.name}"
        template_stem = "incident_opened"
    else:
        subject = f"[RECOVERED] {workspace.name}: {incident.monitor.name}"
        template_stem = "incident_recovered"
    return RenderedNotification(
        subject=subject,
        text_body=render_to_string(
            f"incidents/email/{template_stem}.txt",
            context,
        ),
        html_body=render_to_string(
            f"incidents/email/{template_stem}.html",
            context,
        ),
    )


def send_delivery_message(delivery: NotificationDelivery) -> int:
    rendered = render_notification(delivery)
    message = EmailMultiAlternatives(
        subject=rendered.subject,
        body=rendered.text_body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[delivery.recipient],
        headers={"Message-ID": delivery.message_id},
    )
    message.attach_alternative(rendered.html_body, "text/html")
    return message.send(using="default")
