# Uptime Robot implementation plan

## Definition of done

The project is complete when a clean Docker Compose environment can migrate, create an
administrator, serve the dashboard, schedule HTTP checks, create an incident after the
configured failure threshold, send opening email, suspend until an Owner or Member
acknowledges, continue checking, close after recovery, and send recovery email.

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

## Phase 3: Monitoring domain and dashboard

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

## Phase 5: Incident lifecycle

Status: implemented. Phase 5 checkpoints the selected notification channels and the
notification-enqueue seams; Phase 6 supplies the email outbox and SMTP tasks behind
those stable workflow steps.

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

## Phase 6: Email outbox and retries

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

## Phase 7: Hardening and final verification

- Add CSRF, POST-only mutation actions, secure cookie settings, and production settings.
- Add database indexes for due-monitor dispatch and incident queries.
- Add structured task and workflow logging with workspace, monitor, and incident IDs.
- Add retention settings for check history and Absurd queue cleanup.
- Verify event retention exceeds the maximum expected incident lifetime.
- Add accessibility labels, empty states, validation feedback, and responsive styles.
- Run the complete test suite and an end-to-end Compose smoke test.

Final verification scenario:

1. Create a workspace and email channel.
2. Add a monitor targeting a controllable test endpoint.
3. Make the endpoint fail for the configured number of checks.
4. Confirm one incident and one opening email.
5. Confirm checks continue while the incident waits.
6. Acknowledge as a Member or Owner.
7. Restore the endpoint.
8. Confirm workflow closure and one recovery email.
9. Confirm a Viewer cannot alter any state throughout the scenario.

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
