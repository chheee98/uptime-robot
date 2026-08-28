# Uptime Robot

A multi-tenant uptime monitoring and incident-management application built with
Django 6, PostgreSQL, psycopg 3, and django-absurd.

Phases 1 through 5 provide the runnable task-processing foundation plus accounts,
workspaces, role-based access, monitoring defaults, email-channel management, and the
monitoring dashboard, scheduling, HTTP check execution, and durable incident lifecycle.
The email outbox and SMTP delivery behavior are added in Phase 6.

## Requirements

- Python 3.12 or newer
- PostgreSQL
- Docker with Compose (recommended)

Dependencies are pinned in `requirements.txt`. The project installs the released
`django-absurd` package from PyPI and never imports the adjacent source checkout.

## Run with Docker Compose

```console
cp .env.example .env
docker compose up --build
```

If a default host port is occupied, override `APP_PORT`, `MAILPIT_UI_PORT`,
`MAILPIT_SMTP_PORT`, or `POSTGRES_PORT_PUBLISHED` in `.env`.

Compose starts PostgreSQL, applies migrations and provisions both Absurd queues, then
starts the web server, one beat scheduler, and dedicated monitoring and incident
workers.

- Application: <http://localhost:8000/>
- Workspace list: <http://localhost:8000/workspaces/>
- Health check: <http://localhost:8000/healthz/>
- Django admin: <http://localhost:8000/admin/>
- Mailpit: <http://localhost:8025/>

Create an administrator after the stack is running:

```console
docker compose exec web python manage.py createsuperuser
```

Create repeatable demo data with 12 users, four workspaces, and eight monitors:

```console
docker compose exec web python manage.py seed
```

The seeded admin login is `demo-admin` / `demo12345`. Pass
`--password your-development-password` to use a different password. Running the command
again updates the same `demo-*` records without creating duplicates.

Useful operational checks:

```console
docker compose run --rm web python manage.py check
docker compose run --rm web python manage.py check django_absurd
docker compose run --rm web python manage.py absurd_sync_queues --check
docker compose run --rm test pytest
```

## Local development

PostgreSQL is required; there is intentionally no SQLite fallback.

```console
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
python manage.py migrate
python manage.py seed
python manage.py runserver
```

When running outside Compose, set `POSTGRES_HOST=127.0.0.1` and point the email
settings at a reachable SMTP server. Run the task processes separately:

```console
python manage.py absurd_beat
python manage.py absurd_worker --queue monitoring --concurrency 4
python manage.py absurd_worker --queue incidents --concurrency 2
```

`MONITOR_ALLOW_LOOPBACK_TARGETS=true` allows `localhost`, `*.localhost`, `127.0.0.1`,
and `::1` monitor URLs for development. Keep it disabled in production. A monitoring
worker running in Docker interprets `localhost` as its own container; use
`host.docker.internal` when the monitored development server runs on the host machine.

## Planning documents

- [Architecture](docs/plans/architecture.md) describes tenancy, RBAC, data ownership,
  monitoring, durable incident workflows, email delivery, and deployment topology.
- [Implementation plan](docs/plans/implementation-plan.md) breaks delivery into
  verifiable phases and defines the acceptance criteria and test coverage for each
  phase.

These documents are the implementation baseline. Changes to durable workflow step
names or ordering require a new versioned workflow task rather than modifying an
already-running workflow in place.

## Current runtime topology

- `migrate` is a one-shot dependency of every application process.
- `beat` is the only scheduler instance and dispatches due monitor checks every 30
  seconds.
- `worker-monitoring` consumes the `monitoring` queue.
- `worker-incidents` consumes the `incidents` queue.
- Email uses SMTP only; Mailpit captures development messages.

## Current application behavior

- A signed-in user can create and switch among multiple workspaces.
- Owners manage workspace defaults, members, roles, and email channels.
- Members and Viewers can access workspace dashboards, with reusable RBAC capabilities
  ready for monitor and incident views.
- Tenant URLs and tenant-owned object lookups are always scoped through membership.
- Transactional membership services prevent removing or demoting the final Owner.
- Owners and Members can configure manual or cron monitors, mark URLs Ready, operate
  schedules for the whole workspace, and review check history; Viewers have read-only
  access.
- Owners and Members can queue immediate checks for all Ready URLs. Active Ready cron
  monitors are claimed without blocking concurrent dispatchers, and every scheduled
  slot is idempotent.
- Monitoring workers execute bounded HTTP requests, persist outcomes, and atomically
  update health, completed-check counts, and consecutive failures.
- Threshold failures create one active incident and enqueue an idempotent, checkpointed
  Absurd workflow on the incident queue.
- Owners and Members can acknowledge incidents; Viewers can only read them. Monitoring
  continues while the workflow waits durably for acknowledgment and recovery events.
- Recovery-before-acknowledgment is retained, and a new outage may open after recovery
  even while the previous incident still awaits acknowledgment.
