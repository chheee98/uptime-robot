# Development guide

This guide contains the setup, runtime, and verification information for contributors.
See the project [README](../README.md) for the business concepts and incident flow.

## Stack and requirements

- Python 3.12 or newer
- Django 6.1
- PostgreSQL and psycopg 3; there is intentionally no SQLite fallback
- django-absurd 1.0.0 from PyPI
- Django REST Framework 3.18
- Docker with Compose for the recommended development runtime

Dependencies are pinned in `requirements.txt`. The adjacent `django-absurd` source
checkout is for reference and is not imported by this application.

## Docker Compose setup

```console
cp .env.example .env
docker compose up --build
```

If a default host port is occupied, override `APP_PORT`, `MAILPIT_UI_PORT`,
`MAILPIT_SMTP_PORT`, or `POSTGRES_PORT_PUBLISHED` in `.env`.

Available development endpoints:

- Application: <http://localhost:8000/>
- JSON API: <http://localhost:8000/api/v1/>
- OpenAPI schema: <http://localhost:8000/api/v1/schema/>
- Workspaces: <http://localhost:8000/workspaces/>
- Health check: <http://localhost:8000/healthz/>
- Django admin: <http://localhost:8000/admin/>
- Mailpit: <http://localhost:8025/>

Create an administrator:

```console
docker compose exec web python manage.py createsuperuser
```

Create repeatable demo data with 12 users, four workspaces, and eight monitors:

```console
docker compose exec web python manage.py seed
```

The seeded administrator is `demo-admin` / `demo12345`. Use
`--password your-development-password` to select another password. Re-running the
command updates the same `demo-*` records without duplicating them.

## Local setup

```console
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
python manage.py migrate
python manage.py seed
python manage.py runserver
```

When running outside Compose, set `POSTGRES_HOST=127.0.0.1` and configure a reachable
SMTP server. Start the background processes in separate terminals:

```console
python manage.py absurd_beat
python manage.py absurd_worker --queue monitoring --concurrency 4
python manage.py absurd_worker --queue incidents --concurrency 2
```

## Runtime services

- `db`: PostgreSQL persistence for application and django-absurd state.
- `migrate`: one-shot migration and Absurd queue provisioning dependency.
- `web`: Django application server.
- `beat`: the single scheduler. It dispatches due monitor checks every 30 seconds and
  reconciles overdue recovered incidents every minute.
- `worker-monitoring`: consumes scheduled and manual endpoint checks from the
  `monitoring` queue.
- `worker-incidents`: consumes incident workflows and email delivery from the
  `incidents` queue.
- `mailpit`: captures development SMTP messages.

## Monitoring local services

Set `MONITOR_ALLOW_LOOPBACK_TARGETS=true` to allow `localhost`, `*.localhost`,
`127.0.0.1`, and `::1` targets during development. Keep it false in production.

Inside Docker, `localhost` refers to the monitoring worker container. Use
`host.docker.internal` when the monitored server runs directly on the host machine.
The monitored server must also accept that hostname; otherwise Django may return HTTP
400 because of its `ALLOWED_HOSTS` configuration.

## Frontend API

The versioned API is served under `/api/v1/`. It uses Django sessions and CSRF for the
initial first-party frontend:

1. `GET /api/v1/auth/csrf/` to receive a CSRF cookie and token.
2. `POST /api/v1/auth/login/` with `username`, `password`, and the token in the
   `X-CSRFToken` header.
3. Send cookies with later requests and include `X-CSRFToken` on every mutation.

The workspace is the single writable configuration aggregate:

- `GET /api/v1/workspaces/` returns compact workspace and monitoring summaries.
- `POST /api/v1/workspaces/` creates a workspace with nested monitors, members, and
  email channels atomically.
- `GET /api/v1/workspaces/{slug}/` returns the complete Owner configuration.
- `PUT /api/v1/workspaces/{slug}/` replaces that complete configuration atomically.
- Nested existing rows include `id`; new rows omit it; deletion uses `delete: true`.
- Every existing nested row must be included in `PUT`. Partial updates are rejected.

Focused resource endpoints are read-only and filterable:

- `/api/v1/users/autocomplete/?q=...` searches active users by username or name for
  membership rows. Queries require at least two characters, return at most 20 results,
  and do not expose email or account metadata.
- `/api/v1/workspace-options/timezones/?q=...` searches IANA timezone names.
- `/api/v1/workspaces/{slug}/members/` and `email-channels/`.
- `/api/v1/workspaces/{slug}/monitors/` and nested check history.
- `/api/v1/workspaces/{slug}/monitoring/` for run, activate, and pause actions.
- `/api/v1/workspaces/{slug}/incidents/` for incidents, paginated delivery history,
  and acknowledgment.

A configuration payload has this shape:

```json
{
  "name": "Platform",
  "timezone": "UTC",
  "default_cron_expression": "*/5 * * * *",
  "default_request_timeout_seconds": 10,
  "default_failure_threshold": 3,
  "incident_auto_close_minutes": 1440,
  "monitors": [{
    "id": 12,
    "ready": true,
    "name": "Website",
    "url": "https://example.com",
    "schedule_mode": "cron",
    "cron_expression": "",
    "starts_at": null,
    "ends_at": null,
    "max_checks": null,
    "timeout_seconds": null,
    "failure_threshold": null,
    "expected_status_min": 200,
    "expected_status_max": 399
  }],
  "members": [
    {"id": 7, "username": "owner@example.com", "role": "owner"}
  ],
  "email_channels": [{
    "id": 4,
    "name": "Operations",
    "recipient": "ops@example.com",
    "enabled": true
  }]
}
```

For creation, omit nested IDs and optionally omit the creator from `members`; the API
adds the creator as Owner. A full update must include that Owner row.

Role and monitor schedule-mode fields are small fixed enums represented in the OpenAPI
schema; they do not need autocomplete endpoints.

Every tenant resource is resolved through the signed-in user's workspace membership.
Collections are paginated, cross-workspace identifiers return 404, and errors use a
stable `error` object. Collection query parameters include monitor health, lifecycle,
mode and Ready state; check outcome and execution mode; incident monitor and state;
member role; channel enabled state; delivery kind and delivery state. Supported lists
also accept an `ordering` parameter. Generate the JSON contract with:

```console
python manage.py generateschema --format openapi-json --file openapi.json
```

API collections default to 20 rows, accept `page_size`, and cap it at 100. Authenticated
mutations are throttled per user at 120 requests per minute, and request bodies are
limited to 1 MiB by default. These limits are configurable through `API_PAGE_SIZE`,
`API_MAX_PAGE_SIZE`, `API_MUTATION_RATE`, and `API_MAX_REQUEST_BYTES`.

For a frontend on another origin, add its exact origin to both
`DJANGO_CORS_ALLOWED_ORIGINS` and `DJANGO_CSRF_TRUSTED_ORIGINS`. CORS applies only to
`/api/`, allows credentials, and never uses a wildcard origin.

## Email configuration

Mailpit is the default SMTP server. To send to real addresses, replace the email
settings in `.env`. A typical STARTTLS configuration is:

```dotenv
EMAIL_HOST=smtp.example.com
EMAIL_PORT=587
EMAIL_HOST_USER=uptime@example.com
EMAIL_HOST_PASSWORD=provider-app-password
EMAIL_USE_TLS=true
EMAIL_USE_SSL=false
EMAIL_TIMEOUT=10
DEFAULT_FROM_EMAIL=Uptime Robot <uptime@example.com>
```

Use the provider's SMTP username and app password. Enable only one of
`EMAIL_USE_TLS` and `EMAIL_USE_SSL`; implicit TLS commonly uses port 465 with
`EMAIL_USE_SSL=true`. Restart `worker-incidents` after changing email settings because
that process sends messages.

## Production security

Production HTTPS deployments should set:

```dotenv
DJANGO_DEBUG=false
DJANGO_ALLOWED_HOSTS=api.example.com
DJANGO_CSRF_TRUSTED_ORIGINS=https://app.example.com
DJANGO_CORS_ALLOWED_ORIGINS=https://app.example.com
DJANGO_SESSION_COOKIE_SECURE=true
DJANGO_CSRF_COOKIE_SECURE=true
DJANGO_SECURE_SSL_REDIRECT=true
DJANGO_SECURE_HSTS_SECONDS=31536000
DJANGO_TRUST_X_FORWARDED_PROTO=true
```

Enable `DJANGO_TRUST_X_FORWARDED_PROTO` only behind a proxy that removes untrusted
incoming `X-Forwarded-Proto` headers. Roll out HSTS carefully; include subdomains or
preload only when every affected hostname permanently supports HTTPS. Validate the
deployment configuration with `python manage.py check --deploy`.

The application also sends no-sniff, same-origin referrer/opener, and deny-framing
headers. API validation, throttle, oversized-request, and unexpected-server errors use
the same safe JSON error envelope.

## Retention and operational logs

- Monitor checks older than `MONITOR_CHECK_RETENTION_DAYS` (default 90) are removed in
  bounded daily batches. Trigger checks for incidents that are not closed are retained.
- django-absurd terminal monitoring history defaults to 14 days. Incident workflow and
  event history defaults to 30 days, safely beyond the maximum seven-day automatic-close
  window. Native Absurd cleanup runs daily at 03:00.
- Run `python manage.py cleanup_monitor_checks` for one on-demand application-history
  batch, or `python manage.py absurd_cleanup` for one on-demand Absurd cleanup.
- Worker logs default to one JSON object per line and include workspace, monitor,
  incident, delivery, check, task, queue, and outcome identifiers when relevant. Set
  `DJANGO_LOG_FORMAT=text` for compact local logs.

Do not reduce `ABSURD_INCIDENT_RETENTION_DAYS` to seven days or less. The system check
rejects a value that could remove an acknowledgment or recovery event before its
workflow consumes it.

## Migrations and durable workflows

Apply migrations after pulling model changes:

```console
python manage.py migrate
```

The user normally runs Docker lifecycle and migration commands so they can observe
the process. AI contributors should provide those commands instead of running them
unless explicitly asked.

Released durable workflow history is compatible with its recorded checkpoint names
and order. Do not change `incident_workflow_v1` incompatibly; create a new versioned
workflow for a new sequence.

## Verification

Local verification:

```console
.venv/bin/pytest -q
.venv/bin/python manage.py check
.venv/bin/python manage.py check --deploy
.venv/bin/python manage.py makemigrations --check --dry-run
git diff --check
```

Equivalent Compose checks:

```console
docker compose run --rm web python manage.py check
docker compose run --rm web python manage.py check --deploy
docker compose run --rm web python manage.py check django_absurd
docker compose run --rm web python manage.py absurd_sync_queues --check
docker compose run --rm test pytest
```

Workflow tests use PostgreSQL transaction support, the `dj_absurd` fixture, queue
draining, emitted events, and frozen time. HTTP and SMTP must be mocked; automated
tests must not contact real external services.
