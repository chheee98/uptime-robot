from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework.exceptions import ValidationError as DrfValidationError
from rest_framework.views import exception_handler


def api_exception_handler(exc, context):
    if isinstance(exc, DjangoValidationError):
        detail = (
            exc.message_dict
            if hasattr(exc, "message_dict")
            else {"non_field_errors": exc.messages}
        )
        exc = DrfValidationError(detail=detail)

    response = exception_handler(exc, context)
    if response is None:
        return None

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
