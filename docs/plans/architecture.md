# Uptime Robot architecture

## Objective

Build a server-rendered, multi-tenant uptime monitoring and incident-management
application using Django 6, PostgreSQL, psycopg 3, and django-absurd. Users may own or
join multiple workspaces. Monitoring, incidents, memberships, and notification data
must remain isolated at the workspace boundary.

The application sends email notifications only. It does not use WebSockets, Django
Channels, Celery, Redis, or another queue.

## Project layout

```text
uptime-robot/
├── config/                 Django settings, root URLs, ASGI and WSGI
├── accounts/               Custom user model and authentication
├── tenancy/                Workspaces, memberships, channels, and RBAC
├── monitoring/             Monitors, check history, scheduling, and check tasks
├── incidents/              Incidents, workflows, and email deliveries
├── templates/              Server-rendered pages and email templates
├── static/                 Application styles
├── tests/                  Cross-application and workflow tests
├── docs/plans/             Architecture and implementation plans
├── .gitignore              Python, Django, local environment, and editor ignores
├── compose.yaml
├── Dockerfile
├── manage.py
└── requirements.txt
```

The project installs a pinned `django-absurd` release from PyPI. Development, tests,
and Docker builds do not depend on an adjacent source checkout. Local setup uses a
standard `.venv` and installs dependencies with `pip install -r requirements.txt`;
the project does not use uv or `pyproject.toml` for dependency management.

## Tenant boundary

`WorkspaceMembership` is the source of workspace access. A user can have a different
role in each workspace and can switch among every workspace they belong to.

Tenant URLs carry an explicit workspace slug:

```text
/w/<workspace-slug>/
/w/<workspace-slug>/monitors/
/w/<workspace-slug>/incidents/<incident-id>/
```

Every tenant-aware view resolves the workspace through a membership-scoped queryset.
Every object lookup is then scoped to that workspace. Access to an object in another
workspace returns HTTP 404 and does not disclose whether the object exists.

Authorization is enforced in views and service functions, not only by hiding links or
buttons. Tenant-owned admin models use membership-filtered querysets for staff users;
superusers retain global operational access.

## Roles

| Capability | Owner | Member | Viewer |
| --- | :---: | :---: | :---: |
| View dashboards, monitors, checks, and incidents | Yes | Yes | Yes |
| Configure URLs and run/activate/pause workspace monitoring | Yes | Yes | No |
| Acknowledge incidents | Yes | Yes | No |
| Manage workspace monitoring defaults | Yes | No | No |
| Manage email notification channels | Yes | No | No |
| Add, remove, and change member roles | Yes | No | No |

The application prevents removal or demotion of the final Owner in a workspace.

## Domain model

### Accounts and tenancy

`User`

- Custom Django user model established before the first migration.
- Uses normal Django password authentication.

`Workspace`

- Name and unique slug.
- IANA timezone name.
- Default cron expression, request timeout, and consecutive-failure threshold.
- Creation and modification timestamps.

`WorkspaceMembership`

- Workspace, user, and role (`OWNER`, `MEMBER`, or `VIEWER`).
- Unique constraint on `(workspace, user)`.

`EmailNotificationChannel`

- Workspace, display name, recipient email address, and enabled flag.
- Email is the only supported channel type.

### Monitoring

`Monitor`

- Workspace, name, validated HTTP or HTTPS URL, Ready participation flag, lifecycle
  status, and health.
- Manual or cron execution with optional date/count limits.
- Optional cron, timeout, and failure-threshold overrides with workspace defaults.
- Expected HTTP status range.
- Next scheduled check, last check time, last outcome, and consecutive failures.

`MonitorCheck`

- Workspace and monitor.
- Scheduled slot and actual check timestamp.
- Success flag, HTTP status, response latency, and normalized failure description.
- Unique constraint on `(monitor, scheduled_for)`.

HTTP failures are recorded business outcomes. They do not raise task exceptions.
Unexpected database or programming errors do raise and use Absurd retries.

### Incidents and notifications

`Incident`

- Workspace and monitor.
- Opened, acknowledged, recovered, and closed timestamps.
- Acknowledging user and triggering failure summary.
- Absurd workflow task result identifier for operational traceability.

Acknowledgment and recovery are independent facts. Derived presentation states include
open, acknowledged, recovered-awaiting-acknowledgment, and closed.

Only one unrecovered incident may exist per monitor. A PostgreSQL conditional unique
constraint protects this invariant during concurrent check completion.

`NotificationDelivery`

- Workspace, incident, channel, and message kind (`OPENED` or `RECOVERED`).
- State, attempt count, stable message ID, sent timestamp, and last error.
- Unique constraint on `(incident, channel, message_kind)`.

## Scheduling design

Dynamic monitor rows cannot each be represented by static Django settings. A single
django-absurd beat schedule enqueues `dispatch_due_checks` every 30 seconds.

The dispatcher:

1. Selects Ready, active, due monitors in a short transaction using
   `select_for_update(skip_locked=True)`.
2. Advances each monitor's `next_check_at` to its next cron occurrence without drift.
3. Enqueues one `check_monitor` task per scheduled slot.
4. Uses `monitor-check:<monitor-id>:<scheduled-slot>` as the enqueue idempotency key.

Exactly one beat process runs. Workers are separated into monitoring and incident
queues so a large batch of HTTP checks cannot starve incident email delivery.

Workspace timezone controls display and email formatting. Durable scheduling timestamps
are stored and calculated in UTC.

## Monitor check transaction

The check task performs network I/O outside a database transaction, then applies the
result atomically:

1. Upsert the unique `MonitorCheck` for the scheduled slot.
2. Lock and update the monitor's health counters.
3. If the failure threshold is reached, create the one active incident and enqueue its
   workflow in the same transaction.
4. If an unhealthy monitor becomes healthy, record recovery and emit the incident's
   recovery event in the same transaction.

Retries replay the transaction safely because the check row, incident constraint, and
enqueue idempotency keys prevent duplicated durable effects.

## Incident workflow

Each incident enqueues `incident_workflow_v1` on the incident queue with idempotency key
`incident-workflow:<incident-id>`.

The stable `incident_workflow_v1` order is:

```text
checkpoint: prepare-opening-notification-deliveries
checkpoint: enqueue-opening-email-tasks
await event/checkpoint: wait-for-acknowledgment (incident.ack:<incident-id>)
checkpoint: verify-acknowledgment
await event/checkpoint: wait-for-recovery (incident.recovered:<incident-id>)
checkpoint: close-incident-and-prepare-recovery-notification-deliveries
checkpoint: enqueue-recovery-email-tasks
```

Monitoring continues independently while the workflow is suspended.

Recovery may happen before acknowledgment. Its event is incident-specific and durable,
so after an authorized user acknowledges the incident, the workflow consumes the
existing recovery event and closes immediately. Until acknowledgment, the dashboard
shows the incident as recovered and awaiting acknowledgment. A later outage can open a
new incident because the earlier incident has already recorded recovery.

Workflow step names and ordering are immutable after release. A behavior change creates
`incident_workflow_v2` rather than editing `v1`, preserving replay for running tasks.
Phase 5 installs these stable steps and checkpoints the enabled channel IDs. Phase 6
adds the idempotent outbox and SMTP work behind the two existing enqueue steps.

## Email delivery

Workflow checkpoints create `NotificationDelivery` outbox rows and enqueue one email
task for each row. Enqueue happens in the same database transaction as outbox creation.
The email task uses exponential retry for SMTP failures and returns without sending if
the delivery is already marked sent.

Every message has a stable `Message-ID`. SMTP cannot guarantee literal exactly-once
delivery if a process crashes after the server accepts a message but before the local
sent marker commits. The outbox, unique constraints, checkpoints, task idempotency, and
stable message IDs provide effectively-once delivery under normal replay.

## HTTP safety

- Only `http` and `https` URLs are accepted.
- Requests have bounded connect/read timeouts and response-size limits.
- Redirect depth is capped and each redirect target is validated.
- URL user-info is rejected.
- Cookies are not persisted between checks.
- Private, loopback, link-local, and metadata-network targets are rejected by default
  to reduce server-side request forgery risk.

## Dashboard

The initial interface is intentionally small and server rendered:

- Authentication and workspace switcher.
- Workspace summary with up/down counts and active incidents.
- Monitor list, create/edit form, workspace-level run/activate/pause actions, and recent
  checks.
- The Django admin Workspace form mirrors those three actions and persists inline Ready
  changes before executing an action. The controls are visibly disabled for an
  administrator who is not an Owner or Member of that workspace, while service-level
  RBAC remains authoritative.
- Incident list, incident detail, and acknowledgment form.
- Owner-only workspace settings, members, and email-channel pages.
- Django admin for operational access, including django-absurd's read-only queue data.

Pages use normal requests and optional manual refresh. There are no WebSockets.

## Docker Compose topology

```text
PostgreSQL <- migrate (one-shot)
           <- web
           <- beat (exactly one)
           <- worker-monitoring
           <- worker-incidents

Mailpit    <- SMTP email from worker-incidents
```

Services:

- `db`: PostgreSQL with a readiness health check.
- `migrate`: applies Django migrations and provisions Absurd queues.
- `web`: Gunicorn serving the Django application.
- `beat`: one `absurd_beat` scheduler.
- `worker-monitoring`: consumes dispatcher and monitor-check tasks.
- `worker-incidents`: consumes workflow and email-delivery tasks.
- `mailpit`: local SMTP capture and message inspection.

No Redis or external task broker is required.
