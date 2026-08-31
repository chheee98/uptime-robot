# Uptime Robot architecture

## Objective

Build a multi-tenant uptime monitoring and incident-management backend using Django 6,
PostgreSQL, psycopg 3, and django-absurd. Users may own or join multiple workspaces.
Monitoring, incidents, memberships, and notification data must remain isolated at the
workspace boundary. The server-rendered interface and Django admin support internal
testing and operations; a versioned JSON API is the supported frontend integration
boundary.

The application sends email notifications only. It does not use WebSockets, Django
Channels, Celery, Redis, or another queue.

## Project layout

```text
uptime-robot/
├── config/                 Django settings, root URLs, ASGI and WSGI
├── accounts/               Custom user model, authentication, and accounts/api
├── tenancy/                Workspaces, RBAC, channels, and tenancy/api
├── monitoring/             Monitoring domain, tasks, and monitoring/api
├── incidents/              Incident workflows, email, and incidents/api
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
/api/v1/workspaces/<workspace-slug>/monitors/
/api/v1/workspaces/<workspace-slug>/incidents/<incident-id>/
```

Every tenant-aware view resolves the workspace through a membership-scoped queryset.
Every object lookup is then scoped to that workspace. Access to an object in another
workspace returns HTTP 404 and does not disclose whether the object exists.

Authorization is enforced in HTML/API views and service functions, not only by hiding
controls. Tenant-owned admin models use membership-filtered querysets for staff users;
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

- Name and unique slug. The slug is optional on creation, generated from the name when
  omitted, and immutable after persistence so tenant URLs remain stable.
- IANA timezone name.
- Default cron expression, request timeout, and consecutive-failure threshold.
- Recovered-incident automatic-close timeout, defaulting to 1440 minutes (24 hours).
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
- Automatic-close deadline, actual automatic-close timestamp, and delayed task result
  identifier.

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
2. Replaces a slot more than 60 seconds overdue with one current-time check instead of
   replaying missed availability history.
3. Advances each monitor's `next_check_at` to the next future cron occurrence.
4. Enqueues one `check_monitor` task per selected slot.
5. Uses `monitor-check:<monitor-id>:<scheduled-slot>` as the enqueue idempotency key.

The worker also discards persisted scheduled tasks that are more than 60 seconds old.
Missed checks do not affect monitor counters, health, or incidents; downtime of the
monitoring system is treated as an unknown observation gap. Manual checks are never
discarded by this misfire policy.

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
existing recovery event and closes immediately. Until acknowledgment or the automatic
deadline, the dashboard shows the incident as recovered and awaiting acknowledgment. A
later outage can open a new incident because the earlier incident has already recorded
recovery.

Recording recovery also creates and enqueues the recovery-email outbox rows in the
same transaction. Recovery notification therefore does not wait for acknowledgment.
The workflow's later recovery-delivery checkpoint idempotently reuses those rows after
acknowledgment and closes the incident without sending a duplicate.

Recovery also snapshots the workspace's automatic-close timeout into an incident
deadline and enqueues an idempotent delayed Absurd task. If no authorized user
acknowledges before that deadline, the task closes the incident without inventing an
acknowledging user and emits an internal durable resolution event so the existing v1
workflow can finish. Manual acknowledgment and automatic closure serialize on the
incident row; whichever happens first makes the other path a no-op. A one-minute beat
reconciler handles pre-existing overdue incidents and provides recovery if a dedicated
delayed task was missed.

Workflow step names and ordering are immutable after release. A behavior change creates
`incident_workflow_v2` rather than editing `v1`, preserving replay for running tasks.
Phase 5 installs these stable steps. Phase 6 makes the preparation checkpoints create
the idempotent delivery outbox and makes the enqueue checkpoints reconfirm the
delivery tasks using stable keys.

## Email delivery

Workflow checkpoints create `NotificationDelivery` outbox rows and enqueue one email
task for each row. Enqueue happens in the same database transaction as outbox creation.
The email task uses exponential retry for SMTP failures and returns without sending if
the delivery is already marked sent.

The outbox snapshots the channel name, recipient, and channel ID so delivery history
remains understandable if the channel is later edited or deleted. Opening and recovery
messages include plain-text and HTML bodies, workspace-local timestamps, and a link
constructed from `APP_BASE_URL`.

Recovery messages remain understandable even if their opening message was delayed or
failed. They include the first failed check in the current consecutive-failure run,
the threshold-crossing incident time, recovery time, approximate detected downtime,
and the incident's initial failure summary.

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

## Frontend API boundary

The supported integration surface is a versioned Django REST Framework JSON API under
`/api/v1/`. Each domain application owns an `api/` package containing its DRF router,
URLs, serializers, ViewSets or APIViews, and API-specific permissions. Project routing
only composes those app routes.

DRF views reuse the existing transactional services and RBAC capability checks; they
do not duplicate domain behavior. Serializers own transport validation and explicit
public response fields, while ViewSets model resources and APIViews or custom actions
model commands. Tenant resources are nested beneath the workspace slug, and
cross-workspace identifiers return 404. Responses expose derived roles/capabilities,
effective monitor configuration, health, incident state, and safe delivery status
while hiding internal task payloads and secrets.

Workspace configuration is the API's single writable form aggregate, matching the
Django admin Workspace form. `POST /api/v1/workspaces/` and Owner-only
`PUT /api/v1/workspaces/{slug}/` save workspace defaults, monitors, memberships, and
email channels atomically through writable nested serializers and existing domain
services. Detail returns that complete configuration in one response. Nested IDs are
workspace-scoped; new rows omit IDs, and deletion is explicit. Separate monitor,
membership, and channel endpoints are read-only and filterable. Monitoring lifecycle
commands and incident acknowledgment remain explicit POST actions.

The configuration UI uses bounded authenticated autocomplete endpoints for existing
users and IANA timezones. User search exposes only ID, username, and display name.
Finite role and monitor schedule-mode choices remain enums in the OpenAPI contract.

The first API authentication contract uses Django sessions and CSRF. A future frontend
may use React, Next.js, or another client, and a later token/OAuth adapter may be added
without changing the domain services or resource URLs. Collection endpoints are
paginated, timestamps use timezone-aware ISO 8601 values, errors are consistent, and
the public contract is represented by generated OpenAPI documentation.

Cross-origin API access is disabled until exact frontend origins are configured for
both CORS and CSRF. Credentialed wildcard origins are never allowed. Mutation requests
are rate-limited per authenticated user, request bodies and client-selected page sizes
are capped, and unexpected API failures return a generic JSON error while detailed
diagnostics remain server-side.

## Operations and retention

Due-monitor dispatch and recovered-incident reconciliation use partial PostgreSQL
indexes matching their ready/active and unresolved predicates. Worker and workflow logs
are structured around workspace, monitor, incident, check, delivery, task, and queue
identifiers so one outage can be traced without logging SMTP credentials or task
payloads.

Application check history is retained for 90 days by default and deleted in bounded
daily batches. Evidence referenced by an incident that has not closed is protected.
django-absurd terminal monitoring rows default to 14 days; incident tasks and events
default to 30 days. The incident retention setting must remain longer than the maximum
seven-day recovered-incident automatic-close window, preventing a durable event from
being deleted before its waiting workflow consumes it.

## Reference interface

The existing interface is intentionally small and server rendered. It is retained for
development and operational testing, not treated as the production customer frontend:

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
- `beat`: one `absurd_beat` scheduler for monitor dispatch and incident auto-close
  reconciliation.
- `worker-monitoring`: consumes dispatcher and monitor-check tasks.
- `worker-incidents`: consumes workflow and email-delivery tasks.
- `mailpit`: local SMTP capture and message inspection.

No Redis or external task broker is required.
