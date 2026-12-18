# Why the second Celery task failed

[Project overview](../README.md) · [Runtime reference](reference.md)

The first workflow ran fine. On the second, a worker could fail with `Future attached to a different loop`. The sequence mattered more than the contents of the ticket.

## What outlived the loop

Celery reuses a prefork worker process across tasks. Each [task](../app/workers/tasks.py) calls `asyncio.run()`, which creates a new event loop and closes it when the coroutine returns. A client cached at module scope can survive that loop and try to use the old connection on the next task.

| Resource | What changed |
| --- | --- |
| [Workflow Redis client](../app/core/state_manager.py) | Reset the cached client before entering the next loop. |
| [OpenAI client](../app/services/llm_service.py) | Reset the model client so its HTTP transport starts in the current loop. |
| [SQLAlchemy engine](../app/workers/celery_app.py) | Build the worker engine with `NullPool` so each session releases its connection. |

The database fix had a second wrinkle. Importing `AsyncSessionFactory` directly captured the factory before the worker initialization hook replaced it. The [orchestrator](../app/core/orchestrator.py) now reads the factory from the session module when a run starts.

## What survives a review

A webhook proposal can pause on one worker and resume on another. PostgreSQL stores the pending step, the execution order and the number of plan revisions. After [approval](reference.md#human-review), the next worker checks that the action still matches the review and continues from that step. It does not ask the planner to recreate the action.

An HTTP timeout presents a different problem. A new connection cannot tell us whether the first request reached the receiver. The worker records an [unknown outcome](reference.md#recovery) and leaves the decision to the operator.

## How to check the fix

Run two synthetic jobs sequentially in a single prefork worker process. Confirm both task IDs used the same process and that both reached PostgreSQL, Redis and the model client. A successful first job after a restart misses the transition that caused the error.

The [offline tests](reference.md#tests) cover the approval handoff with SQLite, without a live broker. Testing the event loop issue requires a real worker. Opening a connection for each session adds overhead. I would measure that cost before changing the worker to keep one long-lived loop.
