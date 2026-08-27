from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db import transaction

from monitoring.models import Monitor
from tenancy.models import EmailNotificationChannel, Workspace, WorkspaceMembership


USERS = (
    ("demo-admin", "Demo", "Admin", True),
    ("demo-alice", "Alice", "Owner", False),
    ("demo-bob", "Bob", "Builder", False),
    ("demo-carol", "Carol", "Coordinator", False),
    ("demo-dave", "Dave", "Developer", False),
    ("demo-erin", "Erin", "Engineer", False),
    ("demo-frank", "Frank", "Finance", False),
    ("demo-grace", "Grace", "Support", False),
    ("demo-heidi", "Heidi", "Security", False),
    ("demo-ivan", "Ivan", "Infrastructure", False),
    ("demo-judy", "Judy", "Viewer", False),
    ("demo-mallory", "Mallory", "Manager", False),
)

WORKSPACES = (
    {
        "slug": "demo-acme-operations",
        "name": "Acme Operations",
        "timezone": "Asia/Phnom_Penh",
        "default_cron_expression": "*/5 * * * *",
        "default_request_timeout_seconds": 10,
        "default_failure_threshold": 3,
        "memberships": (
            ("demo-alice", WorkspaceMembership.Role.OWNER),
            ("demo-bob", WorkspaceMembership.Role.MEMBER),
            ("demo-carol", WorkspaceMembership.Role.MEMBER),
            ("demo-judy", WorkspaceMembership.Role.VIEWER),
        ),
        "channels": (
            ("Operations", "demo-ops@example.test", True),
            ("Escalations", "demo-escalations@example.test", True),
        ),
        "monitors": (
            ("Demo company website", "https://example.com/", "cron", ""),
            ("Demo public API", "https://example.com/api/health", "manual", ""),
        ),
    },
    {
        "slug": "demo-commerce-platform",
        "name": "Commerce Platform",
        "timezone": "America/New_York",
        "default_cron_expression": "*/10 * * * *",
        "default_request_timeout_seconds": 8,
        "default_failure_threshold": 2,
        "memberships": (
            ("demo-carol", WorkspaceMembership.Role.OWNER),
            ("demo-dave", WorkspaceMembership.Role.MEMBER),
            ("demo-erin", WorkspaceMembership.Role.MEMBER),
            ("demo-alice", WorkspaceMembership.Role.VIEWER),
            ("demo-frank", WorkspaceMembership.Role.VIEWER),
        ),
        "channels": (("Commerce on-call", "demo-commerce@example.test", True),),
        "monitors": (
            ("Demo storefront", "https://example.org/", "cron", "*/10 * * * *"),
            ("Demo checkout API", "https://example.org/checkout", "manual", ""),
        ),
    },
    {
        "slug": "demo-internal-tools",
        "name": "Internal Tools",
        "timezone": "Europe/London",
        "default_cron_expression": "*/15 * * * *",
        "default_request_timeout_seconds": 12,
        "default_failure_threshold": 4,
        "memberships": (
            ("demo-heidi", WorkspaceMembership.Role.OWNER),
            ("demo-ivan", WorkspaceMembership.Role.MEMBER),
            ("demo-grace", WorkspaceMembership.Role.MEMBER),
            ("demo-bob", WorkspaceMembership.Role.VIEWER),
        ),
        "channels": (
            ("Internal support", "demo-internal@example.test", True),
            ("Audit archive", "demo-audit@example.test", False),
        ),
        "monitors": (
            ("Demo admin portal", "https://example.net/admin", "cron", ""),
            ("Demo documentation", "https://example.net/docs", "manual", ""),
        ),
    },
    {
        "slug": "demo-sandbox",
        "name": "Sandbox",
        "timezone": "UTC",
        "default_cron_expression": "*/30 * * * *",
        "default_request_timeout_seconds": 5,
        "default_failure_threshold": 5,
        "memberships": (
            ("demo-mallory", WorkspaceMembership.Role.OWNER),
            ("demo-admin", WorkspaceMembership.Role.OWNER),
            ("demo-dave", WorkspaceMembership.Role.MEMBER),
            ("demo-erin", WorkspaceMembership.Role.VIEWER),
            ("demo-judy", WorkspaceMembership.Role.VIEWER),
        ),
        "channels": (("Sandbox alerts", "demo-sandbox@example.test", True),),
        "monitors": (
            ("Demo scheduled endpoint", "https://example.com/status", "cron", ""),
            ("Demo manual endpoint", "https://example.org/status", "manual", ""),
        ),
    },
)


class Command(BaseCommand):
    help = "Create idempotent demo users, workspaces, memberships, and email channels."

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--password",
            default="demo12345",
            help="Password assigned to every demo user (default: demo12345).",
        )

    @transaction.atomic
    def handle(self, *args, **options) -> None:
        password = options["password"]
        user_model = get_user_model()
        users = {}

        for username, first_name, last_name, is_admin in USERS:
            user, _ = user_model.objects.update_or_create(
                username=username,
                defaults={
                    "email": f"{username}@example.test",
                    "first_name": first_name,
                    "last_name": last_name,
                    "is_active": True,
                    "is_staff": is_admin,
                    "is_superuser": is_admin,
                },
            )
            user.set_password(password)
            user.save(update_fields=("password",))
            users[username] = user

        membership_count = 0
        channel_count = 0
        monitor_count = 0
        for workspace_spec in WORKSPACES:
            workspace_fields = {
                key: value
                for key, value in workspace_spec.items()
                if key not in {"slug", "memberships", "channels", "monitors"}
            }
            workspace, _ = Workspace.objects.update_or_create(
                slug=workspace_spec["slug"],
                defaults=workspace_fields,
            )
            for username, role in workspace_spec["memberships"]:
                WorkspaceMembership.objects.update_or_create(
                    workspace=workspace,
                    user=users[username],
                    defaults={"role": role},
                )
                membership_count += 1
            for name, recipient, enabled in workspace_spec["channels"]:
                EmailNotificationChannel.objects.update_or_create(
                    workspace=workspace,
                    recipient=recipient,
                    defaults={"name": name, "enabled": enabled},
                )
                channel_count += 1
            for name, url, schedule_mode, cron_expression in workspace_spec["monitors"]:
                Monitor.objects.update_or_create(
                    workspace=workspace,
                    name=name,
                    defaults={
                        "ready": True,
                        "url": url,
                        "schedule_mode": schedule_mode,
                        "status": Monitor.Status.DRAFT,
                        "cron_expression": cron_expression,
                        "starts_at": None,
                        "ends_at": None,
                        "max_checks": None,
                        "next_check_at": None,
                        "timeout_seconds": None,
                        "failure_threshold": None,
                        "expected_status_min": 200,
                        "expected_status_max": 399,
                    },
                )
                monitor_count += 1

        self.stdout.write(
            self.style.SUCCESS(
                f"Seeded {len(USERS)} users, {len(WORKSPACES)} workspaces, "
                f"{membership_count} memberships, {channel_count} email channels, "
                f"and {monitor_count} monitors."
            )
        )
        self.stdout.write("Admin login: demo-admin / " + password)
