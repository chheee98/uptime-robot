from django.contrib import admin
from django.urls import path

from config.views import health, index

urlpatterns = [
    path("", index, name="index"),
    path("healthz/", health, name="health"),
    path("admin/", admin.site.urls),
]

