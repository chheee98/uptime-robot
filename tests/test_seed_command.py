from io import StringIO

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command

from monitoring.models import Monitor
from tenancy.models import EmailNotificationChannel, Workspace, WorkspaceMembership


@pytest.mark.django_db
def test_seed_command_creates_repeatable_demo_tenant_data():
    output = StringIO()

    call_command("seed", password="test-seed-password", stdout=output)
    call_command("seed", password="test-seed-password", stdout=output)

    demo_users = get_user_model().objects.filter(username__startswith="demo-")
    demo_workspaces = Workspace.objects.filter(slug__startswith="demo-")
    demo_memberships = WorkspaceMembership.objects.filter(
        workspace__slug__startswith="demo-"
    )
    demo_channels = EmailNotificationChannel.objects.filter(
        workspace__slug__startswith="demo-"
    )
    demo_monitors = Monitor.objects.filter(workspace__slug__startswith="demo-")

    assert demo_users.count() == 12
    assert demo_workspaces.count() == 4
    assert demo_memberships.count() == 18
    assert demo_channels.count() == 6
    assert demo_monitors.count() == 8
    assert demo_monitors.filter(ready=True).count() == 8
    assert all(
        workspace.memberships.filter(
            role=WorkspaceMembership.Role.OWNER
        ).exists()
        for workspace in demo_workspaces
    )

    admin_user = demo_users.get(username="demo-admin")
    assert admin_user.is_staff
    assert admin_user.is_superuser
    assert admin_user.check_password("test-seed-password")
    assert "Seeded 12 users, 4 workspaces" in output.getvalue()
