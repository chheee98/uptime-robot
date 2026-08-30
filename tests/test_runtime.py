import json
import logging

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.urls import reverse

from config import settings as project_settings
from config.logging import StructuredJsonFormatter
from tenancy.models import MAX_INCIDENT_AUTO_CLOSE_MINUTES


def test_runtime_index_redirects_to_login(client):
    response = client.get(reverse("index"))

    assert response.status_code == 302
    assert response.url.startswith(reverse("login"))


@pytest.mark.django_db
def test_health_checks_postgresql(client):
    response = client.get(reverse("health"))

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "up"}


def test_postgresql_is_the_only_database_backend():
    assert settings.DATABASES["default"]["ENGINE"] == "django.db.backends.postgresql"


def test_absurd_runtime_declares_both_queues_and_scheduler():
    backend = settings.TASKS["default"]

    assert backend["BACKEND"] == "django_absurd.backends.AbsurdBackend"
    queue_options = backend["OPTIONS"]["QUEUES"]
    assert set(queue_options) == {"monitoring", "incidents"}
    assert queue_options["monitoring"]["cleanup_ttl"].endswith(" days")
    assert queue_options["incidents"]["cleanup_ttl"].endswith(" days")
    assert backend["OPTIONS"]["CLEANUP"] == {"schedule": "0 3 * * *"}
    schedule = backend["OPTIONS"]["SCHEDULE"]["dispatch-due-monitor-checks"]
    assert schedule["queue"] == "monitoring"
    assert schedule["cron"] == "*/30 * * * * *"
    auto_close_schedule = backend["OPTIONS"]["SCHEDULE"][
        "close-due-recovered-incidents"
    ]
    assert auto_close_schedule["queue"] == "incidents"
    assert auto_close_schedule["cron"] == "0 * * * * *"
    history_cleanup = backend["OPTIONS"]["SCHEDULE"][
        "cleanup-monitor-check-history"
    ]
    assert history_cleanup["queue"] == "monitoring"
    assert history_cleanup["cron"] == "30 3 * * *"


def test_incident_event_retention_exceeds_maximum_incident_lifetime():
    maximum_days = MAX_INCIDENT_AUTO_CLOSE_MINUTES / (24 * 60)

    assert settings.ABSURD_INCIDENT_RETENTION_DAYS > maximum_days


def test_security_and_api_limits_are_configured():
    assert settings.SECURE_CONTENT_TYPE_NOSNIFF is True
    assert settings.X_FRAME_OPTIONS == "DENY"
    assert settings.SECURE_REFERRER_POLICY == "same-origin"
    assert settings.CORS_ALLOW_CREDENTIALS is True
    assert settings.DATA_UPLOAD_MAX_MEMORY_SIZE > 0
    assert settings.API_PAGE_SIZE <= settings.API_MAX_PAGE_SIZE
    assert settings.REST_FRAMEWORK["DEFAULT_THROTTLE_CLASSES"] == [
        "config.api.throttles.MutationUserRateThrottle"
    ]


def test_structured_log_formatter_includes_domain_identifiers():
    record = logging.LogRecord(
        "monitoring.tasks",
        logging.INFO,
        __file__,
        1,
        "Completed monitor check",
        (),
        None,
    )
    record.workspace_id = 7
    record.monitor_id = 11
    record.outcome = "up"

    payload = json.loads(StructuredJsonFormatter().format(record))

    assert payload["message"] == "Completed monitor check"
    assert payload["workspace_id"] == 7
    assert payload["monitor_id"] == 11
    assert payload["outcome"] == "up"


def test_custom_user_model_is_established():
    assert get_user_model()._meta.label == "accounts.User"


def test_smtp_mailer_supports_authenticated_tls_configuration():
    # Django's test environment replaces the live default mailer with locmem.
    options = project_settings.MAILERS["default"]["OPTIONS"]

    assert project_settings.MAILERS["default"]["BACKEND"] == (
        "django.core.mail.backends.smtp.EmailBackend"
    )
    assert {
        "host",
        "port",
        "username",
        "password",
        "use_tls",
        "use_ssl",
        "timeout",
    } <= options.keys()
