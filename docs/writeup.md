# Keeping a job alive across restarts

[Project overview](../README.md) · [Recovery guide](reference.md#recovery) · [Crash experiments](../benchmarks/crash/)

A worker used to call `asyncio.run()` for every job. The first job could succeed and the second could fail with `Future attached to a different loop`. Celery reused the same process, while cached connections still belonged to the previous event loop.

The first fix discarded cached clients and opened a fresh database connection per session. The current [worker](../app/workers/tasks.py) keeps one `asyncio.Runner` per prefork child. Each job gets a fresh context on that loop. The [process initialization hook](../app/workers/celery_app.py) builds a child-local database pool, and the shutdown hook disposes it before closing the loop. The orchestrator resolves the session factory from the module at runtime so it uses the replacement pool.

## What if a process stops?

A run ID is useful only if a worker can find the job. Previously the API saved the run and then called the broker. A crash between those operations left a queued run with no corresponding message.

1. The API now writes the run and its [dispatch record](../app/services/outbox.py) in the same PostgreSQL transaction. The same rule covers approvals and manual retries.
2. A dispatcher locks a batch of due records with `FOR UPDATE SKIP LOCKED`, reserves them and commits. It publishes only job IDs to Celery. A broker failure or dispatcher crash leaves enough information in PostgreSQL to retry.
3. A worker claims a published record with a conditional update and a unique lease token. The workflow checks the token and expiry before committing its changes. The final status and dispatch completion commit together.
4. The dispatcher can requeue an abandoned planning job. It stops an interrupted approved notification for manual reconciliation. Repeating an approved action with the same run, destination and arguments reuses the previous receipt.

In the [post-publish crash](../benchmarks/crash/results.json), the broker delivered two messages. One worker ran the job and the other ignored it. In the worker crash experiment, classification ran twice. The workflow stored one tool record. Restarts can repeat computation and incur additional model charges.

## What if the receiver already acted?

An HTTP timeout cannot prove that an alert failed. The worker reserves a receipt before sending, and an interrupted request can leave it marked `unknown`. Delivery to an external service is outside the database transaction. Operators must check the receiving system before creating a new action. Changing the destination, payload or run creates a new delivery identity.

## What the load test covers

The [load test](../load_tests/) exercised repeated jobs on real worker processes, using one deterministic log operation in place of planning. It compared the earlier release with durable dispatch, pooled connections and a persistent event loop together. It cannot isolate the effect of any single change or predict live model throughput.
