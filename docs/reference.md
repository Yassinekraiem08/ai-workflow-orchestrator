# Orchestrator reference

[Local setup](../README.md#run-locally) · [Architecture](#architecture) · [API](#api) · [Recovery](#recovery) · [Configuration](#configuration) · [Evaluation](#evaluation) · [Tests](#tests) · [Limitations](#limitations)

## Architecture

1. [FastAPI](../app/api/routes_workflows.py) validates the request, creates a run and queues a Celery task. The client receives a run ID and can disconnect.
2. A [worker](../app/workers/tasks.py) starts the [orchestrator](../app/core/orchestrator.py). The input check can stop the run before classification. With optional semantic caching enabled, a match can return a previous result without repeating tool calls.
3. The classifier picks a route and reports confidence. Low confidence puts the run in `needs_review`. Otherwise, the [planner](../app/core/planner.py) turns the plan into step records.
4. The [executor](../app/core/executor.py) runs each step with context from the earlier steps. A step can request a revised plan. The replanner can insert new steps up to the configured depth.
5. The worker combines step summaries and marks the run complete. The optional [judge](../app/services/judge_service.py) scores the result afterward. A completed run can contain skipped steps.

### State and storage

[Redis](../app/core/state_manager.py) holds the status and shared step context used by the event stream. The [PostgreSQL models](../app/db/models.py) retain four kinds of records.

| Table | Inspect it for |
| --- | --- |
| `workflow_runs` | Original request, status, priority and final response |
| `workflow_steps` | Planned order, input, output and per-step status |
| `tool_calls` | Arguments, tool output, success flag and latency |
| `llm_traces` | Agent, model, token counts, latency and estimated cost |

The two stores can diverge if a worker stops between writes. The [run endpoint](../app/api/routes_runs.py) checks Redis when reading a run and updates PostgreSQL if the statuses differ. See [the worker notes](writeup.md) for the lifetime of database connections across tasks.

## API

Use [Swagger UI](http://localhost:8000/docs) to inspect response models. Commands below assume you have set `BASE`, `API_KEY` and `RUN_ID` as in the [local example](../README.md#run-locally).

Workflow routes accept `X-API-Key` or a bearer token. To use a token, exchange a local API key and pass `Authorization: Bearer $TOKEN` in subsequent requests.

```bash
TOKEN=$(curl -fsS -X POST "$BASE/auth/token" -H "X-API-Key: $API_KEY" | \
  python3 -c 'import json, sys; print(json.load(sys.stdin)["access_token"])')
curl -fsS -H "Authorization: Bearer $TOKEN" "$BASE/workflows/$RUN_ID"
```

| Method | Path | Purpose |
| --- | --- | --- |
| POST | `/auth/token` | Exchange a configured API key for a JWT |
| POST | `/workflows/submit` | Queue a job and return HTTP 202 with its run ID |
| GET | `/workflows/{run_id}` | Read current status and final output |
| GET | `/workflows/{run_id}/steps` | Inspect each step, including skipped steps |
| GET | `/workflows/{run_id}/stream` | Subscribe to server-sent events |
| GET | `/workflows/review-queue` | List runs waiting for review |
| POST | `/workflows/{run_id}/approve` | Requeue a reviewed run and bypass the confidence check |
| POST | `/workflows/{run_id}/retry` | Reset and requeue a failed or dead-letter run |
| GET | `/health` | Check whether the API responds |
| GET | `/metrics` | Read aggregate metrics from PostgreSQL |
| GET | `/metrics/prometheus` | Scrape API metrics |

The [request model](../app/db/schemas.py) accepts an `input_type` from [workflows.yml](../workflows.yml), `raw_input` of 1–10,000 characters and an optional `priority` of 1–10. Priority defaults to 5. The submission handler sends `10 - priority` to Celery. Verify actual processing order under load with your broker before relying on it for urgent work.

The event stream emits `connected`, `step_completed`, `status_changed` and `done`. The stream has a five-minute limit. If it times out, check the run endpoint. It does not stream individual model tokens.

### Human review

When a request reaches `needs_review`, inspect the queue and confirm the chosen ID and intended actions before approving it. Approval starts another execution and can cause external requests.

```bash
curl -fsS -H "X-API-Key: $API_KEY" "$BASE/workflows/review-queue"
```

After reviewing the selected request, approve it using its run ID.

```bash
curl -fsS -X POST -H "X-API-Key: $API_KEY" "$BASE/workflows/$RUN_ID/approve"
```

## Recovery

| Symptom | What happens | Where to look |
| --- | --- | --- |
| Tool raises a retryable exception | Up to three attempts by default, with waits of one and two seconds. A returned `success=false` is logged and returned directly. | [Executor](../app/core/executor.py) |
| Step enters fallback | The step is marked `skipped` and the plan can continue. | [Fallback agent](../app/agents/fallback_agent.py) |
| Agent cannot produce a valid response | The base agent allows up to two retries for handled errors. | [Agent loop](../app/agents/base_agent.py) |
| Exception escapes a Celery task | The task retries up to three times with a 30-second delay, then queues a dead-letter task. A normal return with status `failed` does not trigger this exception path. | [Task wrapper](../app/workers/tasks.py) |
| Job stays queued | Check the worker log, broker URL and whether the worker listens to `workflows`. | [Worker configuration](../app/workers/celery_app.py) |

Before retrying a failed or dead-letter run, inspect the step history for notifications or other actions that could happen twice. Retry starts the workflow again.

```bash
curl -fsS -X POST -H "X-API-Key: $API_KEY" "$BASE/workflows/$RUN_ID/retry"
```

## Configuration

Start with [.env.example](../.env.example). [Settings](../app/config.py) define the defaults and [Compose](../docker-compose.yml) overrides the database, Redis and tracing addresses inside the containers.

| Setting | Local behavior |
| --- | --- |
| `OPENAI_API_KEY` | Provider key for model calls. Keep it separate from the local application keys. |
| `API_KEYS`, `JWT_SECRET` | Comma-separated application keys and a signing secret. Replace the development values. |
| `DATABASE_URL` | Async PostgreSQL URL. Compose exposes PostgreSQL on host port 5433 and uses port 5432 inside its network. |
| `REDIS_URL`, `CELERY_BROKER_URL`, `CELERY_RESULT_BACKEND` | Use the Redis service name inside Compose. |
| `LLM_MODEL_FAST`, `LLM_MODEL_STRONG` | Default model settings are `gpt-4o-mini` and `gpt-4o`. |
| `CONFIDENCE_THRESHOLD` | The default review threshold is 0.65. Tune against labeled examples from your domain. |
| `MAX_REPLAN_DEPTH` | Up to two plan revisions by default. |
| `MAX_TOOL_RETRIES` | Despite the name, this counts total attempts in the tool loop. |
| `MAX_CELERY_RETRIES`, `CELERY_RETRY_DELAY_SECONDS` | Defaults to three retries, 30 seconds apart. |
| `ENABLE_SEMANTIC_CACHE`, `SEMANTIC_CACHE_THRESHOLD` | Cache lookup defaults to off. When enabled, the default similarity threshold is 0.92. |
| `ENABLE_JUDGE`, `ENABLE_SAFETY_CHECK` | Both default to on. |
| `OTEL_ENABLED`, `OTLP_ENDPOINT` | Compose enables tracing and points the exporter at Jaeger. |

### Database and workers

The Compose API runs `alembic upgrade head` before starting FastAPI. Inspect the [revision history](../alembic/versions/) and compare the current schema before resolving any migration conflict.

```bash
docker compose exec api alembic current
docker compose exec api alembic history --verbose
docker compose logs worker
docker compose exec worker celery -A app.workers.celery_app inspect active_queues
```

After editing a model, generate a revision in a development checkout, inspect the generated migration and test it on a disposable database before applying it elsewhere.

```bash
alembic revision --autogenerate -m "describe the schema change"
alembic upgrade head
```

Compose starts the worker with concurrency four and listens on `workflows`, `retries` and `dead_letter`. The supplied Compose configuration persists database data in a volume. Plan Redis persistence separately if you need to retain queued work across restarts. For AWS infrastructure, see [deployment notes](aws-deployment.md) and [Terraform](../terraform/).

### Inspect a live run

- Use the run ID to correlate `docker compose logs api worker` with spans in [Jaeger](http://localhost:16686).
- Check [Prometheus targets](http://localhost:9090/targets) before diagnosing an empty [Grafana dashboard](http://localhost:3000).
- In [aggregate metrics](../app/services/metrics_service.py), `success_rate` is the fraction of runs completed, `avg_latency_ms` averages model call times and `total_cost_usd` sums model cost estimates. End-to-end latency also includes queuing, tools and retries.

## Evaluation

[Workflow evaluation](../scripts/eval.py) submits seven logs, seven emails and six tickets. It submits the batch before polling each run in sequence. Reported polling time omits time spent waiting for earlier runs and can be near zero for work already finished. The [single-prompt script](../scripts/eval_baseline.py) checks the supplied input type and the presence of an action and summary.

Install the Python dependencies as described under [tests](#tests). Both evaluations can incur provider charges. Use test endpoints for notification tools and keep real incident data out of the examples.

```bash
EVAL_API_KEY="$API_KEY" EVAL_HOST="$BASE" python scripts/eval.py
```

The optional single-prompt check reads `OPENAI_API_KEY` from the shell.

```bash
python scripts/eval_baseline.py
```

For a fair comparison, label acceptable actions per case and score both systems against the same labels. Record the elapsed time from submission to the terminal state, along with cache settings, retries, model versions and token counts. Keep completion, action correctness and external delivery separate.

## Extending the service

- **Route.** Define the input type, default route and suggested tools in [workflows.yml](../workflows.yml). Restart the API and worker so both reload the configuration. Check validation and route selection with a new example.
- **Tool.** Implement [BaseTool](../app/tools/base.py) with validated inputs and a `ToolResult`. Register it in the [API](../app/main.py) and [worker](../app/workers/celery_app.py). Update the [tool names](../app/utils/enums.py) and YAML descriptions. Test successful calls, invalid input and failures in [test_tools.py](../tests/test_tools.py).
- **Agent.** Extend [BaseAgent](../app/agents/base_agent.py). Define its model, prompts, tool schema and parser. Connect it to the orchestration or execution loop and mock the model call in [agent tests](../tests/test_agents.py).

## Tests

Use a clean Python 3.12 environment to match the [CI workflow](../.github/workflows/ci.yml). The unit suite uses mocks. The live evaluation scripts are separate.

```bash
python -m pip install -r requirements.txt
ruff check .
pytest tests/ -v                       # Full suite
pytest tests/test_agents.py -v         # Agent unit tests + failure injection
pytest tests/test_api.py -v            # API route tests + metrics
pytest tests/test_tasks.py -v          # Celery retry/dead-letter logic
pytest tests/test_migrations.py -v     # Alembic upgrade/downgrade on SQLite
pytest tests/test_auth.py -v           # JWT + API key auth
pytest tests/test_replanner.py -v      # Re-planning mid-run
pytest tests/test_telemetry.py -v      # OTel span helpers
```

## Limitations

- [Database queries](../app/tools/database_tool.py) use sample records. [Email](../app/tools/email_tool.py) ends at a draft. A generated summary can describe an action the tool never performed.
- [Slack](../app/tools/slack_tool.py), [PagerDuty](../app/tools/pagerduty_tool.py) and [webhooks](../app/tools/webhook_tool.py) can send real requests. The webhook fallback can return `response_body.status == "simulated"` when a call raises an exception. Confirm delivery at the destination.
- The [health and metrics routes](../app/api/routes_health.py) have no workflow authentication dependency. The application records a user identifier but does not provide full tenant isolation. Keep the local stack on a trusted development network.
- The example set covers three input types. Model scores and workflow completion alone cannot establish whether a case was resolved.
