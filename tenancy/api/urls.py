from rest_framework.routers import SimpleRouter

from tenancy.api.views import (
    EmailChannelViewSet,
    WorkspaceMembershipViewSet,
    WorkspaceViewSet,
)


app_name = "tenancy-api"

router = SimpleRouter()
router.register("workspaces", WorkspaceViewSet, basename="workspace")
router.register(
    r"workspaces/(?P<workspace_slug>[-\w]+)/members",
    WorkspaceMembershipViewSet,
    basename="workspace-member",
)
router.register(
    r"workspaces/(?P<workspace_slug>[-\w]+)/email-channels",
    EmailChannelViewSet,
    basename="workspace-email-channel",
)

urlpatterns = router.urls
