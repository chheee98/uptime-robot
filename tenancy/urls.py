from django.urls import path

from tenancy import views

app_name = "tenancy"

urlpatterns = [
    path("workspaces/", views.workspace_list, name="workspace-list"),
    path("workspaces/new/", views.workspace_create, name="workspace-create"),
    path("w/<slug:workspace_slug>/", views.dashboard, name="dashboard"),
    path(
        "w/<slug:workspace_slug>/switch/",
        views.workspace_switch,
        name="workspace-switch",
    ),
    path(
        "w/<slug:workspace_slug>/settings/",
        views.workspace_settings,
        name="settings",
    ),
    path("w/<slug:workspace_slug>/members/", views.member_list, name="members"),
    path(
        "w/<slug:workspace_slug>/members/<int:membership_id>/role/",
        views.member_role_update,
        name="member-role-update",
    ),
    path(
        "w/<slug:workspace_slug>/members/<int:membership_id>/remove/",
        views.member_remove,
        name="member-remove",
    ),
    path("w/<slug:workspace_slug>/channels/", views.channel_list, name="channels"),
    path(
        "w/<slug:workspace_slug>/channels/<int:channel_id>/toggle/",
        views.channel_toggle,
        name="channel-toggle",
    ),
    path(
        "w/<slug:workspace_slug>/channels/<int:channel_id>/edit/",
        views.channel_edit,
        name="channel-edit",
    ),
    path(
        "w/<slug:workspace_slug>/channels/<int:channel_id>/remove/",
        views.channel_remove,
        name="channel-remove",
    ),
]
