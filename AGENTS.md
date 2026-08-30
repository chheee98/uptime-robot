# Uptime Robot agent instructions

Read [README.md](README.md), [docs/development.md](docs/development.md), and the
relevant file in [docs/plans](docs/plans/) before changing the application. Keep those
documents synchronized with product decisions.

## Working rules

- Work only in this `uptime-robot` repository unless the user expands the scope. The
  adjacent `django-absurd` checkout is reference source; do not modify it or the
  separately monitored Stoom project.
- The user runs Docker lifecycle and migration commands to observe the system. Provide
  the command, but run it only when explicitly asked. Read-only Docker diagnostics are
  allowed after explaining their purpose.
- Do not commit unless asked. Preserve unrelated working-tree changes.

## Architecture invariants

- Stack: Django 6.1, PostgreSQL, psycopg 3, and django-absurd 1.0.0. Do not introduce
  SQLite, Celery, Redis, WebSockets, or Django Channels.
- Phase 7's public API uses Django REST Framework with per-app `api/` packages. Keep
  serializers and views as HTTP adapters over existing RBAC and domain services.
- Treat workspace configuration as one Owner-only writable API aggregate: workspace
  defaults, monitors, memberships, and email channels are created or fully updated in
  one atomic request. Keep focused resource endpoints read-only; keep operations as
  explicit actions.
- `WorkspaceMembership` is the tenant boundary. Scope all tenant-owned queries through
  the current workspace and return 404 for cross-workspace object IDs.
- Enforce RBAC in views and services: Owner has full access, Member may operate
  monitors and acknowledge incidents, and Viewer is read-only. Never remove or demote
  the last Owner.
- A workspace has many monitors; each monitor represents one URL. Workspace actions
  apply to monitors marked Ready. Manual checks must not change cron state.
- One static Absurd schedule dispatches due checks; monitor cron configuration remains
  in PostgreSQL. Keep network I/O outside database transactions.
- Monitoring continues during incidents. Acknowledgment and recovery are independent
  durable events, and recovery may happen first.
- Do not change released `incident_workflow_v1` checkpoint names or ordering. Create a
  versioned workflow for incompatible changes.
- Email uses the idempotent `NotificationDelivery` outbox. Opening and recovery emails
  are sent independently; retries must not duplicate already-sent messages.
- Keep cross-origin API access exact-origin and credentialed; every configured CORS
  origin must also be trusted by CSRF. Preserve mutation throttling, request/page caps,
  and sanitized API errors.
- Keep incident task/event retention longer than the maximum incident lifetime. Check
  history cleanup must preserve evidence referenced by incidents that are not closed.
- PostgreSQL constraints and transactional services must protect concurrency and
  tenant invariants. Add migrations for model changes.

## Verification

- Use pytest with PostgreSQL. Mock HTTP and SMTP; never contact real services in tests.
- Workflow tests use transactional database access, `dj_absurd`, `drain()`, emitted
  events, and frozen time instead of live workers or sleeps.
- Add focused tests for changed behavior. Before handoff, run what is practical:

```console
.venv/bin/pytest -q
.venv/bin/python manage.py check
.venv/bin/python manage.py makemigrations --check --dry-run
git diff --check
```
