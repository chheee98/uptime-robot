from django.core.management.base import BaseCommand

from monitoring.services import delete_expired_monitor_checks


class Command(BaseCommand):
    help = "Delete one bounded batch of monitor checks older than the retention period."

    def handle(self, *args, **options):
        deleted = delete_expired_monitor_checks()
        self.stdout.write(f"Deleted {deleted} expired monitor checks.")
