import json
import logging
from datetime import UTC, datetime


STRUCTURED_FIELDS = (
    "workspace_id",
    "monitor_id",
    "incident_id",
    "delivery_id",
    "check_id",
    "task_id",
    "queue",
    "outcome",
    "count",
    "request_method",
    "request_path",
)


class StructuredJsonFormatter(logging.Formatter):
    """Emit compact JSON logs with stable domain identifiers."""

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for field in STRUCTURED_FIELDS:
            value = getattr(record, field, None)
            if value is not None:
                payload[field] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str, separators=(",", ":"))
