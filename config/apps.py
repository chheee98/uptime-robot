from django.contrib.admin.apps import AdminConfig


class UptimeAdminConfig(AdminConfig):
    default_site = "config.admin.UptimeAdminSite"

    def ready(self):
        super().ready()
        from config import checks  # noqa: F401
