# AI Workflow Orchestrator

[Try the sandbox](https://ai-workflow-orchestrator.vercel.app/) · [Explore the results](https://ai-workflow-orchestrator.vercel.app/#benchmarks) · [API reference](docs/reference.md) · [Run locally](#run-locally)

If a worker crashes after sending a page, should its replacement send another one? I built a workflow service that records the attempt, holds uncertain deliveries for review and recovers abandoned jobs.

## Try a lost response

Open **Checkout outage**, select **Response lost** and click **Approve & simulate**. The worker cannot tell whether the receiver acted. It records the outcome as `unknown` and stops. Compare that with **Connection failure, then recovery**, where the worker can safely retry because the connection never opened.

The [Next.js sandbox](demo/) replays recorded Python test outcomes. Four sample plans work without a key. **Try your own input** can use local rules in the browser or send synthetic text to a live model through Vercel AI Gateway. You can revise or decline a proposal. The sandbox cannot page anyone, send emails or issue refunds.

[![Checkout incident awaiting approval, with a connection failure selected for simulation](docs/sandbox.png)](https://ai-workflow-orchestrator.vercel.app/)

## How the Python service works

- **Dispatch.** FastAPI writes the run and a job to PostgreSQL in one transaction. A separate [dispatcher](app/services/outbox.py) sends only the job ID to Celery via Redis. Workers claim jobs with expiring leases. A stale worker cannot commit over a newer one.
- **Plan.** The [orchestrator](app/core/orchestrator.py) classifies the input, creates steps and can revise the plan as new evidence arrives. Redis supplies progress events.
- **Review.** The worker pauses before a webhook, Slack message or PagerDuty action. [Approval](docs/reference.md#human-review) covers one step, its arguments and its configured destination. Another action needs another decision.
- **Execute.** The [executor](app/core/executor.py) reserves a database row before sending. Repeated attempts in the same run reuse the receipt for that tool, destination and payload. A crash can leave the result unknown. A different run or changed payload can send again.

## What I measured

| Experiment | Observation | Evidence |
| --- | --- | --- |
| Queue, 100 clients and 16 worker processes | 100,000 jobs in 440.23 s, 227.15 jobs/s, 1.04 s p95 submission time | [Reproduction and timings](load_tests/) |
| Publisher or worker killed during execution | Three jobs recovered. An interrupted webhook stopped for reconciliation. Approving the same action again caused no second send. | [Four process crashes](benchmarks/crash/) |
| Simulated delivery faults | 250/250 expected outcomes across 50 original and 200 additional scenarios | [Original cases](benchmarks/) · [Fault matrix](benchmarks/reliability/) |
| 100 original actions and 10,000 PostgreSQL replays | All replays suppressed, including 2,000 while the first send was still in flight | [Replay counts](benchmarks/reliability/replay.json) |
| Triage on 250 new synthetic incidents | Full matches rose from 81/250 with the model alone to 179/250 with routing rules. Correct actions rose from 176 to 205. | [Inputs, scoring and misses](benchmarks/triage/) |

**The queue met the throughput goal and missed the latency goal.** Both 100,000-job runs returned every expected result with no duplicate task executions. The [first](load_tests/results/outbox-100k.json) reached 247.52 jobs/s. The [revised API](load_tests/results/two-inserts-100k.json) saved a database write but finished at 227.15 jobs/s. Both exceeded 50 jobs/s and took over a second at p95 to accept a job under saturation. The target was 200 ms. With [scheduled arrivals](load_tests/#how-load-changed-response-time), p95 time from intended submission to response was 15.5 ms at 50 jobs/s, 49.3 ms at 100 jobs/s, 2.14 s at 200 jobs/s and 50.67 s at 300 jobs/s as requests piled up.

Each job parsed a single log line on one machine with real FastAPI, PostgreSQL, Redis and Celery processes. These rates exclude inference, review and notification delivery.

**The combined policy still missed critical incidents.** The model identified 74 of 83 P1 reports. Rules downgraded three to P2. The review screen now flags that disagreement. Across 248 valid model responses, median gateway latency was 841 ms and p95 was 1,737 ms. The two rate-limited requests count as misses. [Compare individual decisions](https://ai-workflow-orchestrator.vercel.app/#triage) or [replay the scores](benchmarks/triage/compare.mjs).

The [old webhook](benchmarks/baseline.json) reported HTTP 200 after a read timeout. The [same fault](benchmarks/timeout_probe.py) now leaves delivery unknown and stops automatic retries. HTTP responses in these tests are simulated. A new run, destination or payload can send again. See the [worker design](docs/writeup.md) for the failure boundaries.

## Run locally

For the web sandbox, use Node.js 24. The samples and saved results run offline after installation. Custom AI planning requires a Vercel identity and a model with zero listed input and output prices. There is no paid fallback.

```bash
cd demo
npm ci
npm test
npm run dev
```

For the Python checks, use Python 3.12 from the repository root. No model credentials are needed.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m pytest -q
python -m benchmarks.run
```

Optional [PostgreSQL checks](benchmarks/reliability/) and [process crashes](benchmarks/crash/) run in temporary local services. See the [load test](load_tests/) for the exact application revision and benchmark settings.

```bash
python -m pip install pgserver==0.1.4 redislite==6.2.912183 kombu==5.7.0
RUN_POSTGRES_TESTS=1 python -m pytest -q
python -m benchmarks.crash
python -m benchmarks.reliability.matrix
python -m benchmarks.reliability.replay
node benchmarks/export.mjs --check
node benchmarks/triage/compare.mjs
```

## Run the Python service

To run the full API and worker, copy `.env.example` to `.env`, set `OPENAI_API_KEY`, a random `API_KEYS` value and a separate random `JWT_SECRET`, then run `docker compose up --build`. Open [Swagger UI](http://localhost:8000/docs) and submit an [example](examples/). Live model calls can cost money. Leave notification settings empty unless you control the test integrations.

Check [queue metrics](docs/reference.md#queue-metrics) at `GET /metrics` for waiting jobs, completions per minute, failures and p95 elapsed time over the last five minutes. The public dashboard displays archived experiments.

**Existing installations** need a [queue migration](docs/reference.md#api) and the new dispatcher. Drain old Celery messages before switching workers. Configure the model key on the worker. The API now rejects per-request `X-OpenAI-Key` headers. The old ECS workflow covers only the API and worker. The [AWS guide](docs/aws-deployment.md) describes the remaining deployment requirements.
