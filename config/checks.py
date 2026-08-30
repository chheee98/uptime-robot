from django.conf import settings
from django.core.checks import Error, register

from tenancy.models import MAX_INCIDENT_AUTO_CLOSE_MINUTES


@register()
def check_uptime_robot_retention(app_configs, **kwargs):
    errors = []
    positive_settings = (
        "API_PAGE_SIZE",
        "API_MAX_PAGE_SIZE",
        "DATA_UPLOAD_MAX_MEMORY_SIZE",
        "MONITOR_CHECK_RETENTION_DAYS",
        "MONITOR_CHECK_CLEANUP_BATCH_SIZE",
        "ABSURD_MONITORING_RETENTION_DAYS",
        "ABSURD_INCIDENT_RETENTION_DAYS",
        "ABSURD_CLEANUP_BATCH_SIZE",
    )
    for name in positive_settings:
        if getattr(settings, name, 0) < 1:
            errors.append(
                Error(
                    f"{name} must be greater than zero.",
                    id="uptime_robot.E001",
                )
            )

    if settings.API_PAGE_SIZE > settings.API_MAX_PAGE_SIZE:
        errors.append(
            Error(
                "API_PAGE_SIZE cannot exceed API_MAX_PAGE_SIZE.",
                id="uptime_robot.E002",
            )
        )

    maximum_incident_days = MAX_INCIDENT_AUTO_CLOSE_MINUTES / (24 * 60)
    if settings.ABSURD_INCIDENT_RETENTION_DAYS <= maximum_incident_days:
        errors.append(
            Error(
                "ABSURD_INCIDENT_RETENTION_DAYS must exceed the maximum incident "
                "automatic-close window so acknowledgment and recovery events remain "
                "available to durable workflows.",
                id="uptime_robot.E003",
            )
        )

    missing_csrf_origins = set(settings.CORS_ALLOWED_ORIGINS) - set(
        settings.CSRF_TRUSTED_ORIGINS
    )
    if missing_csrf_origins:
        errors.append(
            Error(
                "Every DJANGO_CORS_ALLOWED_ORIGINS entry must also be present in "
                "DJANGO_CSRF_TRUSTED_ORIGINS for session-authenticated mutations.",
                hint=", ".join(sorted(missing_csrf_origins)),
                id="uptime_robot.E004",
            )
        )
    return errors
