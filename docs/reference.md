# Orchestrator reference

[Setup](../README.md) · [API](#api) · [Human review](#human-review) · [Recovery](#recovery) · [Configuration](#configuration) · [Evaluation](#evaluation) · [Tests](#tests)

The [public sandbox](https://ai-workflow-orchestrator.vercel.app/) is a separate [Next.js app](../demo/). Its sample incidents simulate execution. Optional AI triage sends a synthetic incident to [Vercel AI Gateway](../demo/lib/gateway.ts) only when the selected model lists zero input and output prices. The site makes no calls to the AWS backend or notification services.

The Python service below can make real requests and incur provider charges. Use synthetic inputs and dedicated test integrations.

## Architecture

1. [FastAPI](../app/api/routes_workflows.py) commits a run and a dispatch record together in PostgreSQL. A [dispatcher](../app/workers/dispatcher.py) publishes only the job ID to Celery.
2. The [worker](../app/workers/tasks.py) runs the [orchestrator](../app/core/orchestrator.py). A safety check can stop processing. An optional cache hit can return a prior answer before classification.
3. The classifier chooses a route. Low confidence pauses the run. The [planner](../app/core/planner.py) saves each step, and the replanner can insert steps as new evidence arrives.
4. The [executor](../app/core/executor.py) runs tools. Every webhook, Slack notification and PagerDuty action requires a separate decision. The worker summarizes those actions from their receipts.
5. The worker combines step summaries. An optional [judge](../app/services/judge_service.py) scores the output after completion. Check for skipped steps before relying on a summary.

### State and storage

[PostgreSQL](../app/db/models.py) holds the authoritative run status. [Redis](../app/core/state_manager.py) supplies progress events and shared step context, which can lag or expire after 24 hours. Reading a run never overwrites it from Redis. See the [worker notes](writeup.md) for connection handling.

| Table | What it records |
| --- | --- |
| `workflow_runs` | Owner, request, priority, status, pending review or final response |
| `workflow_outbox` | Run and job IDs, dispatch attempts, approval reference, availability, lease and completion |
| `workflow_steps` | Step IDs, inputs, outputs, failures and timing |
| `tool_calls` | Tool outcomes and latency, including a reservation before sending a notification |
| `llm_traces` | Agent, model, token counts, latency and estimated cost |

## API

Follow [local setup](../README.md) and open [Swagger UI](http://localhost:8000/docs). These Bash examples use Python 3. Set `BASE=http://localhost:8000`, `API_KEY` to one configured application key and `RUN_ID` to the ID returned by submission.

Workflow routes accept `X-API-Key` or a bearer token issued for the same key. To exchange a key and read a run, use

```bash
TOKEN=$(curl -fsS -X POST "$BASE/auth/token" -H "X-API-Key: $API_KEY" | \
  python3 -c 'import json, sys; print(json.load(sys.stdin)["access_token"])')
curl -fsS -H "Authorization: Bearer $TOKEN" "$BASE/workflows/$RUN_ID"
```

[Authentication](../app/services/auth_service.py) derives the owner ID from the full key. Anyone sharing a key shares its runs. The [read routes](../app/api/routes_runs.py), review queue, retries and approvals check this identity. Another owner's run returns HTTP 404.

**Upgrading the queue.** Pause submissions, drain legacy Celery messages with the old workers and reconcile unfinished jobs first. The [migration](../alembic/versions/c3d4e5f6a1b2_workflow_outbox.py) creates a table without guessing whether existing jobs already sent a notification. Run `alembic upgrade head` before starting the new workers and `python -m app.workers.dispatcher`. Roll out all three services together. An old worker cannot execute a job ID by itself.

**Provider credentials.** The API rejects a nonempty `X-OpenAI-Key` with HTTP 400. Put `OPENAI_API_KEY` on the worker. Durable dispatch must not store per-request provider secrets in a database row or broker message.

**Upgrading an existing database.** Old prefix-only tokens are invalid. Exchange a current key for a new token. Old rows with a raw key, a truncated prefix or no owner are inaccessible through these routes. There is no automatic reassignment. Rotate any key previously stored in plaintext. Removing a key invalidates its tokens, and a replacement key has a new owner ID. See [identity tests](../tests/test_identity.py).

| Method | Path | Purpose |
| --- | --- | --- |
| POST | `/auth/token` | Exchange an application key for a JWT |
| POST | `/workflows/submit` | Queue a job and receive HTTP 202 with the run ID |
| GET | `/workflows/{run_id}` | Read persisted status and output |
| GET | `/workflows/{run_id}/steps` | Inspect arguments, receipts and errors |
| GET | `/workflows/{run_id}/stream` | Subscribe to progress events |
| GET | `/workflows/review-queue` | List your pending decisions |
| POST | `/workflows/{run_id}/approve` | Approve one classification or one specific action |
| POST | `/workflows/{run_id}/retry` | Restart a failed or dead-letter run |
| GET | `/health` | Check that the API responds |
| GET | `/metrics` | Read system-wide aggregates |
| GET | `/metrics/prometheus` | Scrape API metrics |

The [submission schema](../app/db/schemas.py) accepts an `input_type` from [workflows.yml](../workflows.yml), `raw_input` of 1–10,000 characters and a `priority` of 1–10, default 5. The dispatcher passes `10 - priority` to Celery. Broker scheduling determines actual order.

The event stream emits `connected`, `step_completed`, `status_changed` and `done`. It closes at review, a terminal status or a five-minute timeout. Read the persisted status after reconnecting.

### Human review

Inspect the queue and the selected run first.

```bash
curl -fsS -H "X-API-Key: $API_KEY" "$BASE/workflows/review-queue" | python3 -m json.tool
curl -fsS -H "X-API-Key: $API_KEY" "$BASE/workflows/$RUN_ID" | python3 -m json.tool
```

**Classification.** If `status` is `needs_review` and `final_output` is null, an empty POST to `/workflows/{run_id}/approve` requeues classification with the confidence check bypassed. Every external action still requires its own approval.

**Notification.** When `needs_review` contains a JSON string in `final_output`, inspect the exact step. The command below prints the pending action ID, tool and arguments. Check the destination in the worker configuration separately. Its credentials stay off the review screen.

```bash
curl -fsS -H "X-API-Key: $API_KEY" "$BASE/workflows/$RUN_ID" | python3 -c '
import json, sys
run = json.load(sys.stdin)
if run["status"] != "needs_review" or not run["final_output"]:
    sys.exit("No pending notification.")
print(json.dumps(json.loads(run["final_output"]), indent=2))'
curl -fsS -H "X-API-Key: $API_KEY" "$BASE/workflows/$RUN_ID/steps" | python3 -m json.tool
```

Match `step_id` in both responses and check `input_data.tool_arguments`. To authorize that single action, copy its `action_id` at the prompt. This can send a real request.

```bash
read -r -p "Reviewed action ID: " ACTION_ID
if [[ "$ACTION_ID" =~ ^[0-9a-f]{64}$ ]]; then
  curl -fsS -X POST "$BASE/workflows/$RUN_ID/approve" \
    -H "X-API-Key: $API_KEY" -H "Content-Type: application/json" \
    --data "{\"action_id\":\"$ACTION_ID\"}"
fi
```

HTTP 202 confirms that PostgreSQL committed the job. Broker publication can still be pending. The worker checks the run, step, arguments and destination before resuming the saved plan. A changed payload or destination fails the run. A stale ID or missing action approval returns HTTP 409 at the API. A subsequent action, including one added by replanning, pauses again. [Approval tests](../tests/test_approval.py) exercise this sequence.

## Recovery

For an external action, inspect `output_data.tool_result.output.delivery` on the step, along with `error_message`. The [delivery code](../app/tools/delivery.py) distinguishes four outcomes.

| Outcome | Interpretation | Next step |
| --- | --- | --- |
| `accepted` | A webhook returned 2xx, or Slack or PagerDuty also acknowledged the request in its body. | Verify any downstream effect with the receiving service. |
| `not_sent` | Configuration blocked the request or the connection failed before sending. | Check the configured destination and attempt count. |
| `rejected` | The receiver returned an error or an invalid acknowledgment. | Inspect the response status and the receiving service. |
| `unknown` | A send may have occurred. A lost receipt or interrupted worker can leave this state. | Reconcile with the destination before attempting a new delivery. |

Only connection and connection-pool failures before a send trigger automatic notification retries. Default waits are one and two seconds. A rejection or read timeout stops the run. A database write failure can also leave a reservation without a final receipt.

Before sending, the [executor](../app/core/executor.py) reserves a record keyed by run ID, tool, configured destination and normalized arguments. A repeated action in the same run reuses that record, including a failed or unknown outcome. Changing the step ID or timeout alone does not send again. A new run, different destination or changed payload can send again. This offers no guarantee of exactly-once delivery.

- A failed tool stops the run. A [fallback](../app/agents/fallback_agent.py) after a synthesis error can mark a step `skipped` and allow the plan to continue.
- The [dispatcher](../app/services/outbox.py) retries explicit broker errors with exponential delays starting at one second and capped at 60 seconds. Unclaimed messages become eligible for publication again when the publish timeout expires. Duplicate copies must claim the same database job.
- Each guarded worker commit renews the lease. If a worker stops renewing, the dispatcher requeues a planning job within its attempt budget. An interrupted approved job or exhausted budget moves the run to `dead_letter`. Inspect the original receipt and reconcile an ambiguous send before retrying. A normal `failed` result stops the job.
- After checking the step history, POST to `/workflows/{run_id}/retry` to restart a failed or dead-letter run. The run ID stays the same. The planner can choose a different action, which needs a new approval.

## Configuration

Start with [.env.example](../.env.example) and [settings](../app/config.py). [Compose](../docker-compose.yml) sets the database, Redis and tracing endpoints inside containers.

| Setting | Local behavior |
| --- | --- |
| `OPENAI_API_KEY` | Provider key for model calls. Keep it separate from application keys. |
| `API_KEYS`, `JWT_SECRET` | Comma-separated application keys and a signing secret. Replace the development values with long random secrets. |
| `WEBHOOK_URL`, `SLACK_WEBHOOK_URL`, `PAGERDUTY_ROUTING_KEY` | Optional test integrations. Empty values block sending. The planner cannot supply these credentials or choose the endpoint. |
| `DATABASE_URL` | PostgreSQL on host port 5433 in Compose, port 5432 inside its network. |
| `REDIS_URL`, `CELERY_BROKER_URL`, `CELERY_RESULT_BACKEND` | Use the Redis service name inside Compose. |
| `LLM_MODEL_FAST`, `LLM_MODEL_STRONG` | Defaults are `gpt-4o-mini` and `gpt-4o`. |
| `CONFIDENCE_THRESHOLD`, `MAX_REPLAN_DEPTH` | Review below 0.65 confidence and allow two plan revisions by default. |
| `MAX_TOOL_RETRIES` | Total attempts, capped between one and five. Default three. |
| `OUTBOX_MAX_ATTEMPTS`, `OUTBOX_POLL_SECONDS` | Five publication attempts in total. Poll every second when idle. |
| `OUTBOX_PUBLISH_TIMEOUT_SECONDS` | 60 seconds by default. Set above the longest expected wait to claim a job, including broker backlog. The load experiment used 3,600 seconds, delaying recovery of missing messages. |
| `OUTBOX_LEASE_SECONDS` | 300 seconds from a worker claim or last guarded commit. Allow for the longest interval without a commit, including model calls. |
| `DATABASE_POOL_SIZE`, `DATABASE_MAX_OVERFLOW` | Ten connections plus zero overflow per API process by default. Budget additional connections for the dispatcher and workers. |
| `WORKER_CONCURRENCY` | Four prefork children by default in Compose. Each has a separate pool of two connections and one overflow slot. |
| `ENABLE_SEMANTIC_CACHE`, `SEMANTIC_CACHE_THRESHOLD` | Off by default. The optional cache uses a 0.92 similarity threshold. Multiple configured keys disable it. Runs resumed for notification approval skip cache storage. |
| `ENABLE_JUDGE`, `ENABLE_SAFETY_CHECK` | Both default to on. |
| `OTEL_ENABLED`, `OTLP_ENDPOINT` | Compose enables Jaeger tracing. |

### Database and workers

The API runs [Alembic migrations](../alembic/versions/) at startup. Compose waits for API readiness, then starts a dispatcher and workers listening on `workflows`. Dead letters are persisted statuses. PostgreSQL uses a persistent volume. Redis has no dedicated persistent volume.

```bash
docker compose exec api alembic current
docker compose logs dispatcher worker
docker compose exec worker celery -A app.workers.celery_app inspect active_queues
```

Use the run ID to correlate logs with [Jaeger](http://localhost:16686). Check [Prometheus targets](http://localhost:9090/targets) before diagnosing an empty [Grafana dashboard](http://localhost:3000). [AWS deployment notes](aws-deployment.md) describe a separate infrastructure setup.

## Evaluation

| Check | What it measures |
| --- | --- |
| [Queue load test](../load_tests/) | 100,000 scripted jobs through FastAPI, PostgreSQL, Redis and Celery on one host. |
| [Worker recovery](../benchmarks/crash/) | Four process interruptions with PostgreSQL and Redis available throughout. |
| [Expanded reliability](../benchmarks/reliability/) | 200 fault cases and a PostgreSQL stress test with 10,000 replays. |
| [Notification reliability](../benchmarks/README.md) | Fifty fixed scenarios with scripted responses and mock HTTP. A correct refusal can pass. Timing excludes live network, inference, real backoff and human response. |
| [Triage cases](../benchmarks/triage/README.md) | 50 development and 250 held-out synthetic requests with expected input type, priority and acceptable first actions. The scorer does not judge message quality or delivery. |
| [Workflow script](../scripts/eval.py) | Twenty live submissions. It stops polling at review and never approves an action. Sequential polling omits time spent waiting for earlier runs. |
| [Single-prompt script](../scripts/eval_baseline.py) | Checks a supplied input type and required response fields. Its pass rate cannot be compared directly with workflow completion. |

The two live scripts can incur provider charges. In [aggregate metrics](../app/services/metrics_service.py), `success_rate` means runs completed divided by all runs. `avg_latency_ms` averages recorded model calls. `total_cost_usd` sums their estimates. These fields do not measure incident resolution, end-to-end duration or the provider invoice.

## Tests

Use Python 3.12 as in [CI](../.github/workflows/ci.yml). The [delivery](../tests/test_delivery.py), [approval](../tests/test_approval.py) and [ownership](../tests/test_identity.py) checks run without live integrations.

```bash
python -m pip install -r requirements.txt
ruff check .
python -m pytest tests/ -q
python -m benchmarks.run
```

## Limitations

- The [incident lookup](../app/tools/database_tool.py) uses three sample records. The [email tool](../app/tools/email_tool.py) generates a draft and cannot send mail or issue a refund.
- The API authenticates an owner, who can also approve their own runs. It does not enforce a second reviewer. [Health and aggregate metrics](../app/api/routes_health.py) are public. Keep this development stack on a trusted network.
- The offline tests use SQLite and mocked dependencies. They do not establish PostgreSQL concurrency behavior, broker reliability or live notification delivery.

## Queue metrics

`GET /metrics` reports aggregate counts from the database. In `queue`, `depth` counts unfinished `pending` and `published` jobs, including delayed retries and jobs waiting for a worker. `running` counts claimed jobs. Its `expired_leases` subset awaits recovery. Broker delivery and database updates can occur at different times. For runs waiting on a person, check `failure_breakdown.by_status.needs_review` (missing means zero).

The five-minute window uses the latest run status and update time. `queue.completed_runs` and `queue.failed_runs` count completed and failed or dead-lettered runs respectively. Manual retries can change these counts. `queue.completions_per_minute` divides completions by five. `queue.p95_completion_ms` measures creation to last update for completed runs, including queue, retry and review time. It uses nearest rank and returns `null` when no runs completed. Top-level counts span all runs.
