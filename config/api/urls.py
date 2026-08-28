from django.urls import include, path
from rest_framework.permissions import AllowAny
from rest_framework.schemas import get_schema_view

from config.api.renderers import JSONSchemaRenderer


domain_patterns = [
    path("", include("accounts.api.urls")),
    path("", include("tenancy.api.urls")),
    path("", include("monitoring.api.urls")),
    path("", include("incidents.api.urls")),
]

schema_view = get_schema_view(
    title="Uptime Robot API",
    description="Workspace-scoped uptime monitoring and incident management API.",
    version="1.0.0",
    url="/api/v1/",
    patterns=domain_patterns,
    public=True,
    permission_classes=[AllowAny],
    renderer_classes=[JSONSchemaRenderer],
)

urlpatterns = [
    path("schema/", schema_view, name="api-schema"),
    *domain_patterns,
]
