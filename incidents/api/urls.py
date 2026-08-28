from rest_framework.routers import SimpleRouter

from incidents.api.views import IncidentViewSet


app_name = "incidents-api"

router = SimpleRouter()
router.register(
    r"workspaces/(?P<workspace_slug>[-\w]+)/incidents",
    IncidentViewSet,
    basename="workspace-incident",
)

urlpatterns = router.urls
