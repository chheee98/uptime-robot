# Uptime Robot

Uptime Robot watches website URLs in the background and emails your team when a
website goes down or comes back online.

## Features

- Group URLs by workspace and monitor them now or on a schedule.
- Manage access with Owner, Member, and Viewer roles.
- Email the team when a site goes down and when it recovers.

## What's next

- A modern Next.js dashboard for monitoring and workspace management.
- Let each workspace use its own SMTP account to send email alerts.

## Monitoring and incident flow

```mermaid
flowchart TB
    subgraph setup["1 · Set up a workspace"]
        direction LR
        owner[Owner] --> urls[Add URLs to watch]
        owner --> people[Add Members and Viewers]
        owner --> inboxes[Choose alert email inboxes]
    end

    subgraph monitoring["2 · Watch URLs in the background"]
        direction LR
        urls --> start{Run now or schedule}
        start --> check[Check each URL]
        check --> result{Is the website working?}
        result -->|Yes| healthy[Record it as online]
        healthy --> start
        result -->|No| failure[Count the failure]
        failure --> limit{Failure limit reached?}
        limit -->|No| start
    end

    subgraph response["3 · Handle an outage"]
        direction LR
        limit -->|Yes| incident[Open an incident]
        incident --> down[Email: website is down]
        incident --> watch[Keep checking the URL]
        watch --> recovered{Website online again?}
        recovered -->|No| watch
        recovered -->|Yes| recovery[Email: website recovered]
        recovery --> acknowledged{Did Owner or Member acknowledge?}
        acknowledged -->|Yes| closed[Close the incident]
        acknowledged -->|No| automatic[Close automatically after timeout]
    end

    inboxes -. receives .-> down
    inboxes -. receives .-> recovery
    people -. Owner or Member .-> acknowledged
```

## Documentation

- [Development guide](docs/development.md)
- [Architecture](docs/plans/architecture.md)
- [Implementation plan](docs/plans/implementation-plan.md)
- [Monitor scheduling](docs/plans/monitor-scheduling.md)
