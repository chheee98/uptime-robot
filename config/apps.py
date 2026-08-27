from django.contrib.admin.apps import AdminConfig


class UptimeAdminConfig(AdminConfig):
    default_site = "config.admin.UptimeAdminSite"
