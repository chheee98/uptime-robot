from django.contrib.admin import AdminSite


class UptimeAdminSite(AdminSite):
    site_header = "Uptime Robot administration"
    site_title = "Uptime Robot admin"
    index_title = "Site administration"

    app_order = {
        "incidents": 10,
        "monitoring": 20,
        "tenancy": 30,
        "accounts": 40,
        "auth": 50,
        "django_absurd": 60,
    }
    model_order = {
        "django_absurd": {
            "queue": 10,
            "task": 20,
            "run": 30,
            "wait": 40,
            "event": 50,
            "checkpoint": 60,
        }
    }

    def get_app_list(self, request, app_label=None):
        app_list = super().get_app_list(request, app_label)
        for app in app_list:
            ordering = self.model_order.get(app["app_label"], {})
            app["models"].sort(
                key=lambda model: (
                    ordering.get(model["object_name"].lower(), 100),
                    model["name"].lower(),
                )
            )
        return sorted(
            app_list,
            key=lambda app: (
                self.app_order.get(app["app_label"], 100),
                app["name"].lower(),
            ),
        )
