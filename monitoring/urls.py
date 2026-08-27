from django.urls import path

from monitoring import views

app_name = "monitoring"

urlpatterns = [
    path("w/<slug:workspace_slug>/monitors/", views.monitor_list, name="list"),
    path(
        "w/<slug:workspace_slug>/monitors/new/",
        views.monitor_create,
        name="create",
    ),
    path(
        "w/<slug:workspace_slug>/monitors/<int:monitor_id>/",
        views.monitor_detail,
        name="detail",
    ),
    path(
        "w/<slug:workspace_slug>/monitors/<int:monitor_id>/edit/",
        views.monitor_edit,
        name="edit",
    ),
    path(
        "w/<slug:workspace_slug>/monitors/<int:monitor_id>/pause/",
        views.monitor_pause,
        name="pause",
    ),
    path(
        "w/<slug:workspace_slug>/monitors/<int:monitor_id>/resume/",
        views.monitor_resume,
        name="resume",
    ),
]
