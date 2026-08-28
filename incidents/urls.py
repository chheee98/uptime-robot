from django.urls import path

from incidents import views


app_name = "incidents"

urlpatterns = [
    path(
        "w/<slug:workspace_slug>/incidents/",
        views.incident_list,
        name="list",
    ),
    path(
        "w/<slug:workspace_slug>/incidents/<int:incident_id>/",
        views.incident_detail,
        name="detail",
    ),
    path(
        "w/<slug:workspace_slug>/incidents/<int:incident_id>/acknowledge/",
        views.incident_acknowledge,
        name="acknowledge",
    ),
]
