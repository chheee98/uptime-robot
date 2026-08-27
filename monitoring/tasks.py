from django.tasks import task


@task(queue_name="monitoring")
def dispatch_due_checks() -> int:
    """Phase 1 scheduler target; Phase 4 adds database-backed dispatch."""
    return 0

