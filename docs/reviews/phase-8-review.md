# Phase 8 review

Reviewed on 2026-08-31.

Target: `f0472cd` (`Phase 8: Harden API and runtime operations`)

## Findings

### P2: Make check-history cleanup keep pace with writes

Location: `monitoring/services.py:197`

Each daily cleanup deletes at most 5,000 checks. Four monitors running every minute
create 5,760 checks daily, so expired rows accumulate indefinitely. Run cleanup more
frequently or process multiple bounded batches per run.

### P2: Make Absurd cleanup keep pace with task creation

Location: `config/settings.py:230`

Absurd cleanup also runs daily with a 5,000-row limit. The 30-second dispatcher creates
2,880 tasks daily; two one-minute monitors push the monitoring queue beyond 5,000 tasks
daily. Retention therefore cannot prevent unbounded queue-history growth.

### P2: Use a shared cache for API throttling

Location: `config/settings.py:122`

DRF throttling currently uses Django's process-local `LocMemCache`. The production
Gunicorn command starts two workers, so each worker independently allows the configured
mutation rate and resets its counter when restarted. Configure a shared cache, such as
PostgreSQL-backed caching, for a real per-user limit.

## Verification

- `118 passed in 104.04s`
- `python manage.py check` passed.
- `python manage.py check django_absurd` passed.
- Working tree was not modified during the review itself.

The missing coverage is sustained cleanup volume and multi-process throttling.
