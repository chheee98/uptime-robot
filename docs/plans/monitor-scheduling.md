# Monitor scheduling

## Decision

Monitor execution supports two scheduling modes:

- **Manual**: a workspace **Run all ready URLs now** action starts a check for every
  Ready URL.
- **Cron**: the system starts checks automatically from a cron expression.

This keeps the scheduling model small. Recurring intervals are expressed through cron
rather than represented as a third scheduling mode.

Each monitor also has a **Ready** checkbox. Workspace-level monitoring actions include
only Ready URLs. Owners and Members run all Ready URLs immediately or activate all
Ready cron schedules with one action; pausing the workspace stops every active cron
schedule so no active URL is stranded after its Ready checkbox is cleared.

The three workspace actions—**Run all ready URLs now**, **Activate ready schedules**,
and **Pause workspace schedules**—are available on both the application dashboard and
the Django admin Workspace form. Admin form actions save workspace and inline monitor
changes before executing, so a newly changed Ready checkbox applies immediately.

## Cron configuration

A cron monitor stores the following scheduling information:

```text
cron_expression
starts_at          nullable
ends_at            nullable
max_checks         nullable
completed_checks
next_check_at
```

The optional date and count limits are stored alongside the cron expression. They are
not encoded into the expression itself.

## Behavior

- When `starts_at` is absent, an activated monitor is eligible to run immediately.
- When `ends_at` is absent, the schedule has no date limit.
- When `max_checks` is absent, the schedule continues until a user pauses it.
- When `max_checks` is present, the schedule completes after that many successful task
  executions, regardless of whether the monitored endpoint was healthy.
- When both `ends_at` and `max_checks` are present, the schedule completes as soon as
  either limit is reached.
- `completed_checks` counts completed operational checks, not Absurd retry attempts.
- Manual executions do not consume `max_checks` and do not change `next_check_at`.

## Permanent monitoring example

```text
cron_expression: */5 * * * *
starts_at: null
ends_at: null
max_checks: null
```

This runs every five minutes while the URL remains Ready and until a user pauses the
workspace schedules.

## Monitor lifecycle

```text
draft -> active -> paused
                -> completed
```

- `draft`: configuration can be tested but no cron checks are dispatched.
- `active`: scheduled checks are eligible to run while the monitor is Ready.
- `paused`: automatic checks are suspended by a workspace action and may later be
  activated again if the monitor is Ready.
- `completed`: the date or maximum-check limit was reached.

The workspace **Run all ready URLs now** action includes Ready draft, active, and paused
monitors. It creates a manual operational check for each without activating or
resuming it and without altering its cron schedule.

## Dispatch

The single django-absurd beat process continues to enqueue the global due-monitor
dispatcher every 30 seconds. The dispatcher reads monitor cron configuration from
PostgreSQL, calculates due occurrences in the configured workspace timezone, and
enqueues checks on the `monitoring` queue.

Individual monitors are not added to Django's static `TASKS` schedule.
