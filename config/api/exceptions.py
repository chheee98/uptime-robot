import logging

from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.exceptions import RequestDataTooBig, TooManyFieldsSent
from rest_framework.exceptions import ValidationError as DrfValidationError
from rest_framework.response import Response
from rest_framework.views import exception_handler


logger = logging.getLogger(__name__)


def api_exception_handler(exc, context):
    if isinstance(exc, (RequestDataTooBig, TooManyFieldsSent)):
        return Response(
            {
                "error": {
                    "code": "request_too_large",
                    "message": "The request exceeds the configured size limit.",
                }
            },
            status=413,
        )
    if isinstance(exc, DjangoValidationError):
        detail = (
            exc.message_dict
            if hasattr(exc, "message_dict")
            else {"non_field_errors": exc.messages}
        )
        exc = DrfValidationError(detail=detail)

    response = exception_handler(exc, context)
    if response is None:
        request = context.get("request")
        logger.exception(
            "Unhandled API exception",
            extra={
                "request_method": getattr(request, "method", None),
                "request_path": getattr(request, "path", None),
            },
        )
        return Response(
            {
                "error": {
                    "code": "server_error",
                    "message": "The request could not be completed.",
                }
            },
            status=500,
        )

    if response.status_code == 400 and isinstance(response.data, dict):
        response.data = {
            "error": {
                "code": "validation_error",
                "message": "Validation failed.",
                "fields": response.data,
            }
        }
        return response

    detail = response.data.get("detail") if isinstance(response.data, dict) else None
    code = getattr(detail, "code", None) or {
        401: "not_authenticated",
        403: "permission_denied",
        404: "not_found",
        405: "method_not_allowed",
    }.get(response.status_code, "request_error")
    if response.status_code == 403 and str(detail).startswith("CSRF Failed:"):
        code = "csrf_failed"
        detail = "CSRF verification failed."
    response.data = {
        "error": {
            "code": str(code),
            "message": str(detail or "The request could not be completed."),
        }
    }
    return response
