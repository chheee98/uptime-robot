import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.urls import reverse

from config import settings as project_settings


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
    assert backend["QUEUES"] == ["monitoring", "incidents"]
    schedule = backend["OPTIONS"]["SCHEDULE"]["dispatch-due-monitor-checks"]
    assert schedule["queue"] == "monitoring"
    assert schedule["cron"] == "*/30 * * * * *"
    auto_close_schedule = backend["OPTIONS"]["SCHEDULE"][
        "close-due-recovered-incidents"
    ]
    assert auto_close_schedule["queue"] == "incidents"
    assert auto_close_schedule["cron"] == "0 * * * * *"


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
