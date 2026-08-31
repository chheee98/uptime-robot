from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from time import perf_counter
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

import httpx
from croniter import croniter
from django.core.exceptions import ValidationError
from django.db import transaction
from django.tasks import task
from django.utils import timezone
from django_absurd import absurd_params

from monitoring.models import Monitor, MonitorCheck, validate_monitor_url
from monitoring.services import delete_expired_monitor_checks


logger = logging.getLogger(__name__)
DISPATCH_BATCH_SIZE = 100
SCHEDULE_MISFIRE_GRACE = timedelta(seconds=60)
MAX_REDIRECTS = 5
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
RETRY_STRATEGY = {
    "kind": "exponential",
    "base_seconds": 2,
    "factor": 2,
    "max_seconds": 300,
}


@dataclass(frozen=True, slots=True)
class HttpCheckOutcome:
    success: bool
    status_code: int | None
    latency_ms: int
    failure_reason: str = ""


def _utc_iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def _parse_slot(value: str) -> datetime:
    slot = datetime.fromisoformat(value)
    if slot.tzinfo is None:
        raise ValueError("Monitor check slots must include a timezone.")
    return slot.astimezone(UTC)


def _next_cron_slot(monitor: Monitor, slot: datetime) -> datetime:
    local_slot = slot.astimezone(ZoneInfo(monitor.workspace.timezone))
    next_local = croniter(monitor.effective_cron_expression, local_slot).get_next(
        datetime
    )
    if next_local.tzinfo is None:
        next_local = next_local.replace(tzinfo=local_slot.tzinfo)
    return next_local.astimezone(UTC)


def _scheduled_idempotency_key(monitor_id: int, slot: datetime) -> str:
    return f"monitor-check:{monitor_id}:scheduled:{_utc_iso(slot)}"


def _is_stale_scheduled_slot(slot: datetime, now: datetime) -> bool:
    return now - slot > SCHEDULE_MISFIRE_GRACE


def enqueue_monitor_check(
    *,
    monitor_id: int,
    scheduled_for: datetime,
    execution_mode: str,
    idempotency_key: str,
):
    return absurd_params(idempotency_key=idempotency_key).bind(
        run_monitor_check
    ).enqueue(
        monitor_id=monitor_id,
        scheduled_for=_utc_iso(scheduled_for),
        execution_mode=execution_mode,
    )


def _complete_schedule(monitor: Monitor) -> None:
    monitor.status = Monitor.Status.COMPLETED
    monitor.next_check_at = None
    monitor.save(update_fields=("status", "next_check_at", "updated_at"))


def _resume_schedule_after_stale_final_task(
    *,
    monitor_id: int,
    now: datetime,
) -> None:
    """Undo completion that anticipated a final task which is now being skipped."""
    with transaction.atomic():
        monitor = (
            Monitor.objects.select_for_update()
            .filter(pk=monitor_id)
            .first()
        )
        if (
            monitor is None
            or monitor.status != Monitor.Status.COMPLETED
            or monitor.schedule_mode != Monitor.ScheduleMode.CRON
            or not monitor.ready
            or (
                monitor.max_checks is not None
                and monitor.completed_checks >= monitor.max_checks
            )
            or (monitor.ends_at is not None and now >= monitor.ends_at)
        ):
            return

        monitor.status = Monitor.Status.ACTIVE
        monitor.next_check_at = max(now, monitor.starts_at or now)
        monitor.save(update_fields=("status", "next_check_at", "updated_at"))


@task(queue_name="monitoring")
@absurd_params(max_attempts=5, retry_strategy=RETRY_STRATEGY)
def dispatch_due_checks() -> int:
    """Claim due cron slots and enqueue each slot at most once."""
    now = timezone.now()
    enqueued = 0

    with transaction.atomic():
        due_monitors = list(
            Monitor.objects.select_related("workspace")
            .select_for_update(skip_locked=True, of=("self",))
            .filter(
                schedule_mode=Monitor.ScheduleMode.CRON,
                ready=True,
                status=Monitor.Status.ACTIVE,
                next_check_at__isnull=False,
                next_check_at__lte=now,
            )
            .order_by("next_check_at", "pk")[:DISPATCH_BATCH_SIZE]
        )

        for monitor in due_monitors:
            stored_slot = monitor.next_check_at
            if stored_slot is None:
                continue
            if monitor.ends_at and now >= monitor.ends_at:
                _complete_schedule(monitor)
                continue
            if (
                monitor.max_checks is not None
                and monitor.completed_checks >= monitor.max_checks
            ):
                _complete_schedule(monitor)
                continue

            # Availability cannot be reconstructed for periods when this service was
            # offline. Replace an overdue slot with one fresh check at restart time,
            # then resume from the next future cron occurrence.
            slot = (
                now
                if _is_stale_scheduled_slot(stored_slot, now)
                else stored_slot
            )
            next_slot = _next_cron_slot(monitor, slot)
            reaches_count_limit = (
                monitor.max_checks is not None
                and monitor.completed_checks + 1 >= monitor.max_checks
            )
            reaches_date_limit = (
                monitor.ends_at is not None and next_slot >= monitor.ends_at
            )
            if reaches_count_limit or reaches_date_limit:
                monitor.status = Monitor.Status.COMPLETED
                monitor.next_check_at = None
            else:
                monitor.next_check_at = next_slot
            monitor.save(update_fields=("status", "next_check_at", "updated_at"))

            enqueue_monitor_check(
                monitor_id=monitor.pk,
                scheduled_for=slot,
                execution_mode=MonitorCheck.ExecutionMode.SCHEDULED,
                idempotency_key=_scheduled_idempotency_key(monitor.pk, slot),
            )
            enqueued += 1

    if enqueued:
        logger.info(
            "Dispatched due monitor checks",
            extra={"queue": "monitoring", "count": enqueued},
        )
    return enqueued


@task(queue_name="monitoring")
@absurd_params(max_attempts=5, retry_strategy=RETRY_STRATEGY)
def cleanup_monitor_check_history() -> int:
    deleted = delete_expired_monitor_checks()
    logger.info(
        "Cleaned monitor check history",
        extra={"queue": "monitoring", "count": deleted},
    )
    return deleted


def perform_http_check(monitor: Monitor) -> HttpCheckOutcome:
    """Fetch headers only, following a small number of validated redirects."""
    started = perf_counter()
    current_url = monitor.url
    timeout = httpx.Timeout(float(monitor.effective_timeout_seconds))

    try:
        with httpx.Client(
            timeout=timeout,
            follow_redirects=False,
            headers={"User-Agent": "UptimeRobot/1.0"},
        ) as client:
            for redirect_count in range(MAX_REDIRECTS + 1):
                validate_monitor_url(current_url)
                with client.stream("GET", current_url) as response:
                    status_code = response.status_code
                    location = response.headers.get("location")

                if status_code in REDIRECT_STATUSES and location:
                    if redirect_count == MAX_REDIRECTS:
                        latency_ms = round((perf_counter() - started) * 1000)
                        return HttpCheckOutcome(
                            success=False,
                            status_code=status_code,
                            latency_ms=latency_ms,
                            failure_reason="Too many HTTP redirects.",
                        )
                    current_url = urljoin(current_url, location)
                    continue

                success = (
                    monitor.expected_status_min
                    <= status_code
                    <= monitor.expected_status_max
                )
                latency_ms = round((perf_counter() - started) * 1000)
                reason = ""
                if not success:
                    reason = (
                        f"HTTP {status_code} is outside the expected range "
                        f"{monitor.expected_status_min}-{monitor.expected_status_max}."
                    )
                return HttpCheckOutcome(success, status_code, latency_ms, reason)
    except ValidationError as exc:
        reason = f"Unsafe redirect target: {'; '.join(exc.messages)}"
    except httpx.RequestError as exc:
        reason = f"{type(exc).__name__}: {exc}"

    latency_ms = round((perf_counter() - started) * 1000)
    return HttpCheckOutcome(False, None, latency_ms, reason[:500])


@task(queue_name="monitoring")
@absurd_params(max_attempts=5, retry_strategy=RETRY_STRATEGY)
def run_monitor_check(
    monitor_id: int,
    scheduled_for: str,
    execution_mode: str,
) -> int | None:
    """Run one HTTP check and apply its result exactly once per monitor slot."""
    slot = _parse_slot(scheduled_for)
    if execution_mode not in MonitorCheck.ExecutionMode.values:
        raise ValueError(f"Unsupported monitor execution mode: {execution_mode}")

    existing = MonitorCheck.objects.filter(
        monitor_id=monitor_id,
        scheduled_for=slot,
    ).first()
    if existing is not None:
        return existing.pk

    try:
        monitor = Monitor.objects.select_related("workspace").get(pk=monitor_id)
    except Monitor.DoesNotExist:
        logger.info(
            "Monitor was deleted before its check ran",
            extra={"queue": "monitoring", "monitor_id": monitor_id},
        )
        return None

    now = timezone.now()
    if (
        execution_mode == MonitorCheck.ExecutionMode.SCHEDULED
        and _is_stale_scheduled_slot(slot, now)
    ):
        _resume_schedule_after_stale_final_task(
            monitor_id=monitor_id,
            now=now,
        )
        logger.info(
            "Skipped stale scheduled monitor check",
            extra={
                "queue": "monitoring",
                "workspace_id": monitor.workspace_id,
                "monitor_id": monitor_id,
                "scheduled_for": _utc_iso(slot),
            },
        )
        return None

    outcome = perform_http_check(monitor)
    checked_at = timezone.now()

    with transaction.atomic():
        locked_monitor = Monitor.objects.select_for_update().get(pk=monitor_id)
        existing = MonitorCheck.objects.filter(
            monitor=locked_monitor,
            scheduled_for=slot,
        ).first()
        if existing is not None:
            return existing.pk

        check = MonitorCheck.objects.create(
            workspace_id=locked_monitor.workspace_id,
            monitor=locked_monitor,
            execution_mode=execution_mode,
            scheduled_for=slot,
            checked_at=checked_at,
            success=outcome.success,
            status_code=outcome.status_code,
            latency_ms=outcome.latency_ms,
            failure_reason=outcome.failure_reason[:500],
        )

        locked_monitor.last_check_at = checked_at
        if outcome.success:
            locked_monitor.health = Monitor.Health.UP
            locked_monitor.consecutive_failures = 0
        else:
            locked_monitor.health = Monitor.Health.DOWN
            locked_monitor.consecutive_failures += 1

        update_fields = {
            "last_check_at",
            "health",
            "consecutive_failures",
            "updated_at",
        }
        if execution_mode == MonitorCheck.ExecutionMode.SCHEDULED:
            locked_monitor.completed_checks += 1
            update_fields.add("completed_checks")
            if (
                locked_monitor.max_checks is not None
                and locked_monitor.completed_checks >= locked_monitor.max_checks
            ):
                locked_monitor.status = Monitor.Status.COMPLETED
                locked_monitor.next_check_at = None
                update_fields.update(("status", "next_check_at"))

        locked_monitor.save(update_fields=update_fields)

        from incidents.services import (
            open_incident_if_threshold_reached,
            recover_active_incident,
        )

        if outcome.success:
            recover_active_incident(monitor=locked_monitor, check=check)
        else:
            open_incident_if_threshold_reached(
                monitor=locked_monitor,
                check=check,
            )

    logger.info(
        "Completed monitor check",
        extra={
            "queue": "monitoring",
            "workspace_id": monitor.workspace_id,
            "monitor_id": monitor_id,
            "check_id": check.pk,
            "outcome": "up" if outcome.success else "down",
        },
    )
    return check.pk
