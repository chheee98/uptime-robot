import pytest
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.urls import reverse

from config.admin import UptimeAdminSite


@pytest.mark.django_db
def test_admin_orders_product_apps_before_framework_and_queue_data(client):
    superuser = get_user_model().objects.create_superuser(
        username="admin-order",
        password="test-password",
        email="admin-order@example.test",
    )
    client.force_login(superuser)

    response = client.get(reverse("admin:index"))

    assert response.status_code == 200
    assert isinstance(admin.site, UptimeAdminSite)
    assert [app["app_label"] for app in response.context["app_list"]] == [
        "incidents",
        "tenancy",
        "accounts",
        "auth",
        "django_absurd",
    ]
    absurd_app = response.context["app_list"][-1]
    assert [model["object_name"] for model in absurd_app["models"]] == [
        "Queue",
        "Task",
        "Run",
        "Wait",
        "Event",
        "Checkpoint",
    ]
