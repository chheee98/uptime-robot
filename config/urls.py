from django.contrib import admin
from django.urls import include, path

from config.views import health, index

urlpatterns = [
    path("", index, name="index"),
    path("healthz/", health, name="health"),
    path("accounts/", include("django.contrib.auth.urls")),
    path("", include("tenancy.urls")),
    path("", include("monitoring.urls")),
    path("", include("incidents.urls")),
    path("admin/", admin.site.urls),
]
