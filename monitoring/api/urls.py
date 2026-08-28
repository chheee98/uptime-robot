from rest_framework.routers import SimpleRouter

from monitoring.api.views import MonitorViewSet, WorkspaceMonitoringViewSet


app_name = "monitoring-api"

router = SimpleRouter()
router.register(
    r"workspaces/(?P<workspace_slug>[-\w]+)/monitors",
    MonitorViewSet,
    basename="workspace-monitor",
)
router.register(
    r"workspaces/(?P<workspace_slug>[-\w]+)/monitoring",
    WorkspaceMonitoringViewSet,
    basename="workspace-monitoring",
)

urlpatterns = router.urls
