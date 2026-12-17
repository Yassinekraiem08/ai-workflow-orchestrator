# Why the second Celery task failed

[Project overview](../README.md) · [Runtime reference](reference.md)

The first workflow ran fine. On the second, a worker could fail with `Future attached to a different loop`. The sequence mattered more than the contents of the ticket.

## The lifetime mismatch

Celery’s prefork pool reuses a worker process for many tasks. Inside [each task](../app/workers/tasks.py), `asyncio.run()` starts a new event loop, runs the workflow and closes the loop. An async client cached at module scope can survive longer than the loop that opened its connections.

On the next task, the worker can pick up that client and try to reuse a connection tied to the previous loop. Three resources needed attention.

| Resource | What changed |
| --- | --- |
| [Redis](../app/core/state_manager.py) | Reset the cached client before entering the new loop. |
| [OpenAI](../app/services/llm_service.py) | Reset the model client so its HTTP transport starts in the current loop. |
| [SQLAlchemy](../app/workers/celery_app.py) | Build the worker engine with `NullPool` so a session releases its connection instead of returning it to a pool shared across loops. |

The database fix had a second wrinkle. Importing `AsyncSessionFactory` directly captured the factory before the worker’s initialization hook replaced it. The [orchestrator](../app/core/orchestrator.py) now reads the factory from the session module when a run starts.

## Testing the failure mode

To reproduce this class of problem, run two jobs sequentially in one worker process. Check both run IDs in the logs and verify that the second job reaches the database, Redis and the model client. One successful request after a restart misses the exact transition that caused the failure.

Opening a database connection for each session adds overhead. If connection setup becomes a bottleneck, I’d measure that cost against a worker design that owns one long-lived event loop.
