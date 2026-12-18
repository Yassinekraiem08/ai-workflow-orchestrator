# What survives a process crash?

This experiment kills a disposable publisher or Celery worker with `SIGKILL`. The next
process uses the same private PostgreSQL database and Redis broker. A second record
of publish attempts, task starts and mock receiver calls lives outside the database.
That lets the checks catch a repeated action even if a new transaction overwrites the
previous result.

All four checks passed. Three workflows finished. In the fourth, the receiver
saw exactly one request across two approvals. The failed retry is the expected
result because the first request may already have taken effect.

| Interruption | Observed recovery |
| --- | --- |
| Before the publisher sends the reserved job | After the publish deadline, a new publisher sends the job. One worker completes it. |
| After Redis accepts the message, before any worker starts | Waiting past the deadline deliberately produces two messages. The worker runs one log analysis and ignores the duplicate. |
| After the worker claims the job, inside classification | The lease expires. A second worker starts classification again and finishes the job. |
| After a mock webhook receives an approved request, before the worker saves a receipt | The interrupted job goes to `dead_letter`. The harness deliberately retries the same run and approves the same payload again. The executor reports an unknown result and blocks a second send. |

[Recorded event counts](results.json) · [Checks](__main__.py) · [Interruption points](child.py) · [Outbox](../../app/services/outbox.py)

## Reproduce

Run from the repository root on Linux in an unprivileged Python 3.12 environment.

```bash
python -m pip install -r requirements.txt pgserver==0.1.4 redislite==6.2.912183 kombu==5.7.0
python -m benchmarks.crash --output /tmp/crash-results.json
diff -u benchmarks/crash/results.json /tmp/crash-results.json
```

For a single scenario, append `--only before`, `--only after`, `--only worker` or
`--only receiver` to the benchmark command. The process exits on a failed assertion.
The version metadata in the output can differ across installations.

## Boundaries

The harness calls FastAPI in-process. It uses the real SQL transaction, dispatcher,
Celery task, orchestrator, tool registry, approval endpoint and duplicate check.
The private cluster uses the ORM schema. The worker uses the solo pool so the
interruption kills the whole worker. Classification, planning and summarization
return fixed outputs. HTTPX intercepts the webhook request in memory. The example
doesn't call an external model or service.

The worker lease is two seconds and the publish timeout is five seconds for these
drills. The harness waits for actual expiry. It assumes the broker and database
survive. It doesn't test network partitions or measure production recovery time.
Worker code can run twice. The last check covers the same run, destination and
payload. An unknown receipt needs operator reconciliation before any new send.
