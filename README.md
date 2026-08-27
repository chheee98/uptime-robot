# Uptime Robot

A planned multi-tenant uptime monitoring and incident-management application built
with Django 6, PostgreSQL, psycopg 3, and django-absurd.

The application installs a pinned django-absurd release from PyPI and does not depend
on a local source checkout.

Local development uses the conventional virtual-environment workflow:

```console
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

The project does not use uv for dependency management.

## Planning documents

- [Architecture](docs/plans/architecture.md) describes tenancy, RBAC, data ownership,
  monitoring, durable incident workflows, email delivery, and deployment topology.
- [Implementation plan](docs/plans/implementation-plan.md) breaks delivery into
  verifiable phases and defines the acceptance criteria and test coverage for each
  phase.

These documents are the implementation baseline. Changes to durable workflow step
names or ordering require a new versioned workflow task rather than modifying an
already-running workflow in place.
