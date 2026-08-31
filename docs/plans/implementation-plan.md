# Uptime Robot implementation plan

## Definition of done

The project is complete when a clean Docker Compose environment can migrate, schedule
HTTP checks, create an incident after the configured failure threshold, send opening
and recovery email, wait durably for acknowledgment and recovery, and close the
incident safely. A documented, versioned API must expose the complete user-facing
workflow without requiring Django admin or the server-rendered reference interface.

All automated tests must use PostgreSQL. Workflow tests must execute through
django-absurd's `dj_absurd` fixture with transaction-enabled pytest database access.

## Phase 1: Project and runtime

- Create the Django 6 project and application packages.
- Use `python -m venv .venv` for local development and a conventional
  `requirements.txt` installed with pip. Do not add uv dependency management or a
  `pyproject.toml`.
- Add a standard `.gitignore` covering `.venv`, Python bytecode and caches, pytest and
  coverage output, `.env` and local secrets, local database files, collected static
  files, uploaded media, editor metadata, and operating-system artifacts.
- Add Python 3.12+, psycopg 3, a pinned django-absurd release from PyPI, pytest,
  pytest-django, time-machine, Gunicorn, and an HTTP client.
- Ensure Docker and local dependency installation never reference the adjacent
  django-absurd source checkout.
- Configure PostgreSQL exclusively; do not add an SQLite fallback.
- Configure Absurd queues for monitoring and incidents.
- Add Dockerfile, Compose services, health checks, environment template, and README.
- Add a one-shot migration service before web, beat, and worker startup.
- Verify `manage.py check`, migrations, and queue provisioning.

Acceptance criteria:

- A clean `.venv` can install the project dependencies with
  `python -m pip install -r requirements.txt`.
- `docker compose up --build` brings every long-running service to a healthy state.
- Django and django-absurd system checks pass.
- Both declared queues are provisioned and visible in Django admin.

## Phase 2: Accounts, workspaces, and RBAC

- Create the custom user model before other application migrations.
- Implement Workspace, WorkspaceMembership, and EmailNotificationChannel.
- Generate a unique workspace slug when omitted during creation and keep it immutable
  afterward.
- Add workspace creation with the creator atomically assigned as Owner.
- Add workspace switching and membership-aware navigation.
- Implement reusable workspace resolution and role guards.
- Protect final-Owner invariants in transactional services.
- Register tenancy models in a tenant-aware Django admin.

Acceptance tests:

- A user can own one workspace and be a Member or Viewer in others.
- A Viewer cannot mutate monitors or acknowledge incidents.
- A Member cannot modify workspace settings, channels, or memberships.
- An Owner can perform all workspace operations.
- Cross-workspace object identifiers return 404.
- The final Owner cannot be removed or demoted.
- A blank creation slug is generated uniquely, while an existing workspace slug cannot
  be cleared or changed.

## Phase 3: Monitoring domain and dashboard

- Treat the server-rendered dashboard and Django admin as internal/reference interfaces
  for development and operational testing, not as the final customer frontend.
- Implement monitor execution modes and lifecycle according to
  [Monitor scheduling](monitor-scheduling.md).
- Implement Monitor and MonitorCheck with database constraints and indexes.
- Resolve effective monitor configuration from monitor overrides and workspace defaults.
- Validate URLs and expected status configuration.
- Add a Ready participation checkbox to each monitor.
- Build monitor list, create/edit, workspace-level run/activate/pause, and check-history
  pages.
- Expose the same workspace monitoring actions on both the application dashboard and
  the Django admin Workspace form; admin actions save inline Ready changes first.
- Render admin monitoring actions disabled, with an explanation, when the signed-in
  administrator is not an Owner or Member of that workspace.
- Build the workspace dashboard summary.
- Add admin registrations and useful filters.

Acceptance tests:

- Workspace defaults are used when a monitor override is absent.
- Monitor overrides take precedence when present.
- Tenant filtering is enforced on every monitor and check view.
- Viewers have read-only access and Owners/Members can manage monitors.
- Workspace actions include only Ready URLs, except workspace pause which stops every
  active cron schedule.

## Phase 4: Scheduling and HTTP checks

- Add the static 30-second dispatcher beat schedule.
- Add workspace-level Run now, Activate schedules, and Pause schedules actions.
- Claim due monitors with short `skip_locked` transactions.
- Advance `next_check_at` without schedule drift.
- Skip stale cron slots after scheduler or worker downtime, queue one fresh check, and
  resume from the next future cron occurrence.
- Enqueue check tasks with slot-based idempotency keys.
- Perform bounded HTTP requests and normalize outcomes.
- Store one check row per scheduled slot.
- Atomically update monitor state and failure counters.
- Configure exponential retries for infrastructure failures.

Acceptance tests:

- Two dispatcher executions cannot enqueue distinct tasks for the same monitor slot.
- Replaying a check does not create a second check row or increment failure twice.
- HTTP error responses and transport failures count as monitor failures.
- Internal database errors retry without being misreported as endpoint failures.
- A successful check resets consecutive failures.
- Run now queues all Ready non-completed URLs without changing their cron lifecycle.
- Automatic dispatch ignores URLs not marked Ready.
- Restarting after downtime does not replay missed checks or create historical health,
  failure, incident, or `max_checks` effects.
- Persisted stale scheduled tasks are discarded, while manual Run now tasks still run.

## Phase 5: Incident lifecycle

Status: implemented. Phase 5 establishes the notification preparation and enqueue
checkpoints; Phase 6 supplies the email outbox and SMTP tasks behind those stable
workflow steps.

- Implement Incident and its conditional active-outage constraint.
- Open one incident when the effective threshold is reached.
- Enqueue `incident_workflow_v1` with an incident-specific idempotency key.
- Add the authorized acknowledgment POST endpoint.
- Emit acknowledgment and recovery events transactionally.
- Implement checkpointed notification, event waits, and closure.
- Build incident list and detail pages with derived states.

Acceptance tests:

- Failures below threshold do not create an incident.
- Repeated or concurrent threshold failures create exactly one active incident.
- The workflow checkpoints opening channel selection and notification work once, then
  waits for acknowledgment.
- Viewer and cross-workspace acknowledgment attempts are rejected without an event.
- Owner and Member acknowledgment wake the correct workflow only.
- Monitoring continues while the workflow waits.
- Recovery after acknowledgment closes the incident.
- Recovery before acknowledgment is retained and closes immediately after acknowledgment.
- A new outage after recovery can create a new incident even if the old incident is
  still awaiting acknowledgment.
- Recovered incidents auto-close after the workspace deadline when nobody acknowledges;
  the default deadline is 24 hours and manual acknowledgment prevents automatic close.

## Phase 6: Email outbox and retries

Status: implemented.

- Implement NotificationDelivery and its uniqueness constraint.
- Render plain-text and HTML opening and recovery messages.
- Use stable message IDs and workspace-local timestamps.
- Enqueue email tasks in the transaction that creates delivery rows.
- Retry SMTP failures exponentially and record attempt diagnostics.
- Expose delivery history in incident detail and admin.

Acceptance tests:

- Each enabled workspace channel gets one opening and one recovery delivery.
- Workflow replay does not create duplicate delivery rows.
- Already-sent delivery tasks return without sending again.
- Transient SMTP failures retry and ultimately mark the delivery sent.
- Disabled channels receive no newly-created deliveries.
- Recovery email is queued immediately when recovery is recorded, including when the
  incident is still awaiting acknowledgment.
- Recovery email contains a self-contained outage window and failure evidence so it is
  understandable even when the opening email was delayed or failed.

## Phase 7: Frontend API

Status: implemented. This phase exposes the existing product capabilities for a
separate frontend project. The frontend technology is intentionally undecided; the API
must be usable by React, Next.js, or another HTTP client without coupling the backend
to it.

### Structure and contract

- Add a versioned JSON API under `/api/v1/`.
- Put each application's API code in its own Python package:
  `accounts/api/`, `tenancy/api/`, `monitoring/api/`, and `incidents/api/`.
- Keep API `urls.py`, `views.py`, `serializers.py`, and API-specific permissions inside
  those packages. Existing application `urls.py` and `views.py` remain for the
  server-rendered reference interface.
- Compose the app-level API routes at the project boundary; do not place domain
  endpoints directly in `config/urls.py`.
- Add and pin Django REST Framework. Use DRF serializers for input validation and
  explicit response fields, ViewSets for resource-oriented endpoints, and APIViews or
  `@action` methods for commands such as run now, activate, pause, and acknowledge.
- Keep each app's DRF router and URL declarations inside its `api/` package, then
  compose them beneath `/api/v1/` at the project boundary.
- Generate an OpenAPI schema from the implemented DRF contract.
- Keep business rules in the existing services and RBAC layer. DRF serializers and
  views handle HTTP input/output, then call the same services as the current views and
  admin actions.
- Use explicit response field allowlists. Do not expose secrets, SMTP credentials,
  internal task payloads, or implementation-only workflow state.
- Return datetimes as timezone-aware ISO 8601 values, use consistent validation/error
  responses, and paginate collection and history endpoints.
- Model the Django admin Workspace form as one API aggregate. Workspace create and full
  update accept nested monitors, memberships, and email channels in one atomic request;
  workspace detail returns the same related data in one response. Existing nested rows
  use their IDs, new rows omit an ID, and removal requires `delete: true`.
- Do not support partial workspace updates. `PUT` represents a complete configuration
  submission and must include every existing nested row, including rows marked for
  deletion.

### Authentication and tenant safety

- Provide session login, logout, CSRF bootstrap, and current-user endpoints for an
  initial first-party frontend. Keep domain endpoints independent of the authentication
  mechanism so a future token or OAuth layer does not require rewriting services.
- Nest tenant resources beneath the workspace slug and resolve every workspace through
  the authenticated user's membership.
- Apply the existing Owner, Member, and Viewer capabilities to API reads and mutations.
  Cross-workspace identifiers return 404.
- Implement DRF authentication and permission classes as HTTP adapters around Django
  sessions and the existing tenancy RBAC capabilities; authorization remains enforced
  again by domain services.
- Return the user's workspace role and derived capabilities so a frontend can render
  available actions without treating that metadata as the authorization boundary.

### API resources

- Accounts: authenticated user/session information.
- Workspace form assistance: limited authenticated user autocomplete for membership
  rows and IANA timezone autocomplete. Do not expose user email or account metadata in
  autocomplete results; fixed role and schedule-mode choices remain OpenAPI enums.
- Workspaces: a compact list with health and incident counts; atomic nested create;
  Owner-only aggregate configuration detail and full update; dashboard summary.
- Memberships and email channels: configured through the workspace aggregate, with
  separate Owner-only read/filter endpoints for focused views.
- Monitors: configured through the workspace aggregate, with separate read/filter
  endpoints exposing health, effective configuration, and paginated check history.
- Workspace monitoring actions: run all Ready URLs now, activate Ready cron schedules,
  and pause workspace schedules. Action responses report the affected or queued count.
- Incidents: list, retrieve derived state and delivery history, and acknowledge as an
  authorized user.

Acceptance tests:

- An API client can complete the existing workspace, monitoring, and incident flow
  without using HTML pages or Django admin.
- Unauthenticated requests fail consistently, and session mutations enforce CSRF.
- Owner, Member, and Viewer API permissions match the existing capability matrix.
- Cross-workspace resource IDs return 404 and never disclose another tenant's data.
- API mutations reuse domain services, including final-Owner protection, Ready monitor
  selection, schedule semantics, incident acknowledgment, and enqueue idempotency.
- Workspace configuration create/update is atomic, scopes every nested ID to that
  workspace, rejects partial nested submissions, and rolls back all changes on error.
- Workspace list responses include useful monitor health, Ready, active-schedule,
  incident, member, and enabled-channel counts without loading the full configuration.
- User and timezone autocomplete endpoints are authenticated, bounded, sanitized, and
  covered by the OpenAPI document.
- Lists are paginated and support documented filtering or ordering where useful for a
  modern dashboard: monitors, checks, incidents, members, channels, and deliveries.
- Validation errors are field-addressable and stable enough for frontend forms.
- Serializer and ViewSet tests cover validation, writable/read-only fields, query
  scoping, action permissions, and response shapes.
- The generated OpenAPI document covers every public endpoint and response.

## Phase 8: Hardening and final verification

Status: implemented. The Compose smoke scenario remains an explicit release check run
by the developer because Docker lifecycle commands are developer-operated in this
repository.

- Add CSRF, POST-only mutation actions, secure cookie settings, and production settings.
- Harden API trusted origins, CORS policy if deployed cross-origin, throttling for
  mutation endpoints, request-size limits, and security headers.
- Add database indexes for due-monitor dispatch and incident queries.
- Add structured task and workflow logging with workspace, monitor, and incident IDs.
- Add retention settings for check history and Absurd queue cleanup.
- Verify event retention exceeds the maximum expected incident lifetime.
- Keep the internal/reference interface usable with basic accessibility labels, empty
  states, and validation feedback; production frontend design remains a separate
  project.
- Verify API query counts, pagination limits, schema generation, and error sanitization.
- Run the complete test suite and an end-to-end Compose smoke test.

Implementation notes:

- Exact-origin credentialed CORS is opt-in and must agree with trusted CSRF origins.
- API mutations are throttled per authenticated user; request size and pagination are
  capped through environment settings.
- Monitor checks are cleaned in bounded batches, while native django-absurd cleanup
  uses separate monitoring and incident retention windows. Incident event retention is
  system-checked against the maximum incident lifetime.
- Partial indexes match due-monitor, active-incident, and automatic-close queries.
- Background logs include stable domain identifiers and API 500 responses do not expose
  internal exception text.

Final verification scenario:

1. Authenticate an API client and create a workspace and email channel.
2. Add and activate a monitor targeting a controllable test endpoint through the API.
3. Make the endpoint fail for the configured number of checks.
4. Confirm through the API that one incident exists and one opening email was created.
5. Confirm checks continue while the incident waits.
6. Acknowledge through the API as a Member or Owner.
7. Restore the endpoint.
8. Confirm workflow closure and one recovery email through the API.
9. Confirm a Viewer can read permitted resources but cannot alter state.

## Test commands

The finished project should expose documented commands equivalent to:

```console
docker compose run --rm test pytest
docker compose run --rm web python manage.py check
docker compose run --rm web python manage.py check django_absurd
```

Workflow tests use `pytest.mark.django_db(transaction=True)`. Durable sleep/event tests
use `dj_absurd.drain()`, `dj_absurd.emit()`, and `dj_absurd.freeze_time()` rather than a
live worker or wall-clock sleeps.
