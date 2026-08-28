from rest_framework.renderers import JSONOpenAPIRenderer


class JSONSchemaRenderer(JSONOpenAPIRenderer):
    media_type = "application/json"
    format = "json"
