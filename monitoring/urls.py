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
        "w/<slug:workspace_slug>/monitors/run/",
        views.workspace_run_now,
        name="workspace-run-now",
    ),
    path(
        "w/<slug:workspace_slug>/monitors/schedules/activate/",
        views.workspace_activate_schedules,
        name="workspace-activate",
    ),
    path(
        "w/<slug:workspace_slug>/monitors/schedules/pause/",
        views.workspace_pause_schedules,
        name="workspace-pause",
    ),
]
