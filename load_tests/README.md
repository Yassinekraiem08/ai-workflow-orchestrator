# How fast can the queue drain?

[Harness](scale.py) · [All captures](results/) · [Notification tests](../benchmarks/) · [Model evaluation](../benchmarks/triage/)

Two runs each submitted 100,000 synthetic log jobs through 100 clients to 16 Celery worker processes. In both, the database and the worker trace matched every accepted ID to one execution and the expected result. The test uses a real HTTP API, PostgreSQL, Redis and Celery, with a short deterministic log parser in place of model calls.

| Version | Jobs/s | API p50 | API p95 | Result p95 | Sampled queue peak | Drain |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| [Initial outbox](results/outbox-100k.json) | 247.52 | 311 ms | 1,070 ms | 15.11 s | 4,776 | 6.40 s |
| [Two inserts](results/two-inserts-100k.json) | 227.15 | 379 ms | 1,042 ms | 15.81 s | 4,578 | 2.92 s |

**The API missed the 200 ms p95 target at saturation.** In the [first version](https://github.com/Yassinekraiem08/ai-workflow-orchestrator/tree/3e0cefb7d9a148d3c74f21b5547ecb3322e36863) the transaction inserted a pending run and a job, then updated the run to queued. The [revision](https://github.com/Yassinekraiem08/ai-workflow-orchestrator/tree/c9c8c7a96fcae8a830a4a6555b8db42e5eee7ef1) inserts the run as queued and writes its job. [SQL and rollback tests](../tests/test_outbox.py) check both statements. The second run had a slightly lower API p95 and lower throughput. These single observations on a shared host do not establish a speedup. Brief low-priority database checks also overlapped startup.

## How load changed response time

Each [paced run](pacing.md) scheduled arrivals for three minutes using the two-insert API, 16 Celery processes and a pool of 100 HTTP clients. Clients could be idle. The last two columns start their clocks at the scheduled arrival, including time spent waiting for a client. This makes overload visible.

| Offered jobs/s | Completed jobs/s | Peak HTTP in flight | HTTP p95 | Scheduled to response p95 | Scheduled to result p95 |
| ---: | ---: | ---: | ---: | ---: | ---: |
| [50](results/paced-50.json) | 50.00 | 11 | 14.0 ms | 15.5 ms | 49.8 ms |
| [100](results/paced-100.json) | 99.99 | 57 | 41.5 ms | 49.3 ms | 107.5 ms |
| [200](results/paced-200.json) | 198.91 | 100 | 953.0 ms | 2,142.8 ms | 2,672.6 ms |
| [300](results/paced-300.json) | 226.21 | 100 | 1,004.1 ms | 50,667.7 ms | 58,045.2 ms |

The service finished all 117,000 scheduled jobs, including the drain period. At 200 jobs/s the client pool filled up. Requests could wait before leaving the load generator. Counting HTTP time alone would have missed much of that delay. At 300 jobs/s the generator fell behind by up to 12,755 requests. The table includes a complete rerun after an earlier 300 jobs/s attempt was interrupted.

## Short comparison

Each row covers 1,000 jobs with 100 clients. Both versions run on one shared Linux host reporting nine logical CPUs. Each run starts with fresh services. The earlier app published inside the request. The revised app commits a durable job, uses a separate publisher, caps API connection pools and reuses worker event loops. This comparison includes all those changes together.

| Application | Worker slots | Jobs/s | API p95 | Result p95 | Drain |
| --- | ---: | ---: | ---: | ---: | ---: |
| [Direct publish](results/direct-1.json) | 1 | 28.37 | 1,688 ms | 28.34 s | 29.75 s |
| [Outbox](results/outbox-1.json) | 1 | 84.96 | 707 ms | 9.22 s | 9.17 s |
| [Direct publish](results/direct-4.json) | 4 | 71.36 | 875 ms | 10.34 s | 10.59 s |
| [Outbox](results/outbox-4.json) | 4 | 155.68 | 697 ms | 2.20 s | 1.87 s |
| [Direct publish](results/direct-16.json) | 16 | 84.51 | 3,567 ms | 3.75 s | 0.06 s |
| [Outbox](results/outbox-16.json) | 16 | 162.28 | 1,622 ms | 2.86 s | 1.27 s |

In the short outbox runs, raising the worker count from four to 16 added 4% throughput while API p95 more than doubled. The [two-insert variant](results/two-inserts-1k.json) was also tested at 16 slots. It finished 158.07 jobs/s with an 864 ms API p95 on the short workload.

In a separate [10-client check](results/outbox-10-clients.json) with 16 slots and the same 1,000 jobs, submission p95 was 178 ms versus 1,622 ms at 100 clients. Each point is one observation. Shared CPU contention and cold database connections can affect these numbers.

## What runs at saturation

1. Each client opens a connection, checks `/health` and waits at a barrier. It posts one numbered error log at a time to [`/workflows/submit`](../app/api/routes_workflows.py). It sends a fresh request after each response and never retries. Peak concurrency counts unfinished HTTP calls at the client.
2. Two Uvicorn processes authenticate requests. PostgreSQL stores each run. In the revised application, a separate process calls [`dispatch_pending`](../app/services/outbox.py) in batches of 200 with 15 ms between empty polls. Celery delivers the jobs through Redis.
3. After a worker claims a job, the harness substitutes a single [log analysis](../app/tools/log_tool.py) call for planning and execution. It checks the error count and returns the original sequence number. The [worker](../app/workers/tasks.py) persists the result. In the earlier version the fixture calls the original status writer.
4. The harness reconciles HTTP 202 IDs against the database and a separate append-only log of every fixture invocation. It checks outputs, missing and repeated jobs, broker work and outbox completion. [Negative controls](../tests/test_scale.py) inject discrepancies into the scorer.

The test excludes model inference, external notifications and human review. It cannot establish live model capacity or exactly-once delivery. The separate [Locust workload](locustfile.py) generates exploratory HTTP traffic and can invoke paid services on its target.

## Reading the captures

- Durations use the same host clock and nearest-rank percentiles. API time ends at the response. Result time ends at the database update timestamp just before commit. Jobs/s divides reconciled completions by elapsed time from the barrier through the later of the last response or final result timestamp.
- The trace records cumulative responses and completions, plus API p95 for each interval. The sampler waits 250 ms between observations in short runs and three seconds in the large run. Counts are read sequentially. Queue peaks are sampled lower bounds. PostgreSQL's queued jobs overlap with Redis messages, so the two depths must not be added.
- Each run creates an isolated loopback database on memory-backed temporary storage and a Redis server with persistence off. The publication timeout was raised from 60 to 3,600 seconds to avoid premature redelivery under backlog. This delays recovery after a lost publication. Worker leases start on claim and last 300 seconds.

## Reproduce

Use a non-root Linux account with Python 3.12. From the repository root in a new virtual environment, install the dependencies and run the harness.

```bash
python -m pip install -r requirements.txt
python -m pip install pgserver==0.1.4 redislite==6.2.912183 kombu==5.7.0
current=$(mktemp -d)
git archive c9c8c7a96fcae8a830a4a6555b8db42e5eee7ef1 app workflows.yml | tar -x -C "$current"
python load_tests/scale.py --app "$current" --jobs 100000 --workers 16 --clients 100 --drain-timeout 1800 --output /tmp/batch.json
for rate in 50 100 200 300; do
  python load_tests/scale.py --app "$current" --workers 16 --clients 100 --rate "$rate" --jobs "$((180*rate))" --output "/tmp/paced-$rate.json"
done
```

Both versions used Redis client 6.4.0 because the [earlier pin](https://github.com/Yassinekraiem08/ai-workflow-orchestrator/commit/5a89384780c2de4369740a6a46bf8e27e3aab307) was incompatible with the installed Kombu transport. The [measured application](https://github.com/Yassinekraiem08/ai-workflow-orchestrator/tree/3e0cefb7d9a148d3c74f21b5547ecb3322e36863) is pinned below so later edits do not change either comparison. The source digest hashes sorted relative paths and file bytes for all Python files under `app/`.

```bash
before=$(mktemp -d)
after=$(mktemp -d)
base=5a89384780c2de4369740a6a46bf8e27e3aab307
git archive "$base" app workflows.yml | tar -x -C "$before"
git archive 3e0cefb7d9a148d3c74f21b5547ecb3322e36863 app workflows.yml | tar -x -C "$after"
python load_tests/scale.py --app "$after" --jobs 100000 --workers 16 --clients 100 --drain-timeout 1800 --output /tmp/measured.json

for slots in 1 4 16; do
  python load_tests/scale.py --app "$before" --workers "$slots" --output "/tmp/direct-$slots.json"
  python load_tests/scale.py --app "$after" --workers "$slots" --output "/tmp/outbox-$slots.json"
done
python load_tests/scale.py --app "$after" --workers 16 --clients 10 --output /tmp/diagnostic.json
```
