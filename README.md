# AI Workflow Orchestrator

A multi-agent LLM system for triaging logs, support tickets, and emails. It classifies each input, builds a plan, and can revise that plan as tools return results. Retries, a dead-letter queue, and a human review queue handle different failure modes.

**[▶ Live Demo](https://ai-workflow-orchestrator.vercel.app)** · [API Docs](http://ai-workflow-orch-prod-alb-851576625.us-east-1.elb.amazonaws.com/docs) · [Examples](examples/) · [Eval Harness](scripts/eval.py)

![CI](https://github.com/Yassinekraiem08/ai-workflow-orchestrator/actions/workflows/ci.yml/badge.svg)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
![License MIT](https://img.shields.io/badge/license-MIT-green)

---

## Quick Start

```bash
git clone https://github.com/Yassinekraiem08/ai-workflow-orchestrator.git
cd ai-workflow-orchestrator
cp .env.example .env          # add your OPENAI_API_KEY
docker compose up
```

The API is now running at `http://localhost:8000`. Submit your first workflow:

```bash
# Get a token
TOKEN=$(curl -s -X POST http://localhost:8000/auth/token \
  -H "X-API-Key: dev-key-changeme" | python3 -c "import sys,json; print(json.load(sys.stdin)['access_token'])")

# Submit a workflow
curl -X POST http://localhost:8000/workflows/submit \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"input_type":"log","raw_input":"ERROR: DB connection pool exhausted after 3 retries","priority":1}'
```

**Observability stack** (included):
| Service | URL |
|---------|-----|
| API + Swagger | http://localhost:8000/docs |
| Jaeger traces | http://localhost:16686 |
| Prometheus | http://localhost:9090 |
| Grafana | http://localhost:3000 (admin/admin) |

---

## Problem

A triage workflow needs a way to recover when a notification fails, a database lookup returns unexpected results, or the classifier is uncertain. The orchestrator supports these cases through the following features.

- **Multi-step execution** with dependencies between steps
- **Fault tolerance** — retries, fallbacks, dead-letter queues
- **Observability** — per-run traces, token usage, cost tracking, distributed tracing
- **Async, distributed execution** that scales across workers
- **Structured agent outputs** with schema validation
- **Human-in-the-loop** — confidence gates for low-certainty classifications

---

## What the evaluation measures

Both scripts use the same 20 examples covering seven logs, seven emails, and six support tickets. Each answers a different question.

| Script | What counts as a pass | What remains untested |
|---|---|---|
| [Workflow evaluation](scripts/eval.py) | The harness observes a `completed` status. | Whether the diagnosis was right or a notification reached its recipient. |
| [Single-prompt baseline](scripts/eval_baseline.py) | The JSON response matches the supplied input type and includes a nonempty action and summary. | Whether the suggested action would resolve the incident. |

A workflow can complete after skipping a failed step. The baseline receives the input type as a hint. Comparing these pass rates would give a misleading picture of triage quality.

The [previous local report](https://github.com/Yassinekraiem08/ai-workflow-orchestrator/blob/6bf8076298284db570b3b3295de3302de146e95d/README.md#L505-L522) recorded 19 of 20 workflows reaching `completed`. This is a historical completion count. The report does not include a per-case review of the actions taken.

[Run both checks locally](#evaluation-harness) and inspect the individual cases.

---

## Architecture

```mermaid
flowchart TD
    A["Client\n(Browser / API)"] -->|"POST /workflows/submit"| B["FastAPI\n+ JWT Auth"]
    B -->|"enqueue"| C["Celery Worker\n(Redis broker, priority queue)"]
    C --> D["Orchestrator"]

    D --> E["Safety Gate"]
    E -->|"blocked"| F["SAFETY_BLOCKED"]
    E -->|"safe"| G["Semantic Cache\n(Redis)"]
    G -->|"cache hit"| H["COMPLETED (cached)"]
    G -->|"miss"| I["ClassifierAgent\ngpt-4o-mini"]
    I -->|"conf < 0.65"| J["NEEDS_REVIEW\n⏸ human approves via API"]
    I -->|"conf ≥ 0.65"| K["PlannerAgent\ngpt-4o-mini"]
    K --> L["Execution Loop"]

    L --> M["ExecutorAgent\ngpt-4o"]
    M --> N{"Tool Call"}
    N --> T1["log_analysis"]
    N --> T2["email_draft"]
    N --> T3["database_query"]
    N --> T4["webhook"]
    N --> T5["slack_notification"]
    N --> T6["pagerduty_incident"]

    M -->|"needs_replan=True"| R["RePlannerAgent\ngpt-4o-mini"]
    R -->|"inject new steps"| L
    L -->|"all steps done"| Q["LLM-as-Judge\n(quality score)"]
    Q --> S["Semantic Cache store"]
    S --> Z["COMPLETED ✓"]

    D -.->|"metrics"| P1["Prometheus"]
    D -.->|"traces"| P2["Jaeger (OTel)"]
    D -.->|"state"| P3["Redis"]
    D -.->|"audit trail"| P4["PostgreSQL"]
```

### Workflow lifecycle

```
PENDING → QUEUED → RUNNING → COMPLETED
                           ↘ FAILED → (retry up to 3×) → DEAD_LETTER
                           ↘ NEEDS_REVIEW → (human approves) → QUEUED → ...
                           ↘ SAFETY_BLOCKED
```

---

## Key Design Decisions

| Decision | Choice | Why |
|---|---|---|
| Agent outputs | OpenAI function calling (`tool_choice: required`) | Gives each agent a structured response to validate |
| Multi-model routing | `gpt-4o-mini` for classify/plan, `gpt-4o` for execute | Separates model selection for planning and execution |
| Confidence gate | Classifier confidence < 0.65 → `needs_review` | Prevents low-certainty classifications from executing autonomously |
| State store | Redis (hot) + Postgres (write-through) | Keeps current status in Redis and persists run history in Postgres |
| Context passing | Shared `run_context` dict in Redis | Step N can reference any prior step's output |
| Celery ↔ async | `asyncio.run()` in task body | Keeps core logic idiomatic async; `NullPool` prevents connection exhaustion |
| Retry strategy | Tool (3×, exponential backoff) + Celery (3×, 30s) | Handles transient tool failures and full worker crashes independently |
| Priority queue | `celery_priority = 10 - api_priority` inversion | Celery's 0=highest scale vs. API's 1=highest UX convention |

---

## Examples

The [`examples/`](examples/) directory illustrates three workflows with step-by-step traces.

| Scenario | Input | Route | Highlights |
|----------|-------|-------|------------|
| [Log incident](examples/log_incident/) | DB connection pool exhausted | `log_triage` | 5-step plan, **RePlannerAgent injects step** after log analysis reveals idle connections |
| [Ticket escalation](examples/ticket_escalation/) | P1 checkout 503 | `ticket_escalation` | Looks up a sample incident and plans PagerDuty and Slack notifications |
| [Email response](examples/email_response/) | Duplicate charge | `email_response` | Drafts a response for review |

---

## Custom Workflow Types (YAML config)

Add new input types, routes, and tools by editing `workflows.yml` — no Python changes needed:

```yaml
# workflows.yml
input_types:
  github_pr:
    description: "GitHub pull request events requiring review or action"
    default_route: pr_review

routes:
  pr_review:
    tools: [webhook, database_query]

tools:
  webhook:
    description: "Send an HTTP notification to an arbitrary external endpoint"
```

Changes take effect on the next worker restart. The classifier prompt, planner tool list, and API validation all update automatically from the config.

---

## Stack

- **Python 3.11+** · FastAPI · Pydantic v2 · SQLAlchemy 2.x async · Alembic
- **Celery** · **Redis** (broker + state) · **PostgreSQL** (persistence)
- **OpenAI API** (`gpt-4o` + `gpt-4o-mini`) · **Docker Compose**
- **Prometheus** · **Grafana** · **Jaeger** (OpenTelemetry OTLP)

---

## Project Structure

```
app/
├── main.py                   FastAPI app factory, lifespan, tool registration
├── config.py                 Centralized settings (pydantic-settings)
├── api/
│   ├── deps.py               Auth dependency (JWT Bearer + API key)
│   ├── routes_auth.py        POST /auth/token
│   ├── routes_workflows.py   POST /submit, POST /{id}/retry, POST /{id}/approve
│   ├── routes_runs.py        GET /{id}, GET /{id}/steps, GET /{id}/stream, GET /review-queue
│   └── routes_health.py      GET /health, GET /metrics, GET /metrics/prometheus
├── core/
│   ├── orchestrator.py       Run lifecycle owner; confidence gate; cost attribution
│   ├── executor.py           Single step execution + tool retries + fallback
│   ├── planner.py            ExecutionPlan → DB step records
│   ├── router.py             task_type → canonical route mapping
│   └── state_manager.py      Redis + Postgres dual-store abstraction
├── agents/
│   ├── base_agent.py         OpenAI function-calling contract; retry loop; Prometheus instrumentation
│   ├── classifier_agent.py   → ClassificationOutput (task_type + confidence)
│   ├── planner_agent.py      → ExecutionPlan
│   ├── replanner_agent.py    → ReplanDecision (add/skip steps mid-run)
│   ├── executor_agent.py     → StepExecutionOutput
│   └── fallback_agent.py     Triggered on step failure; marks step SKIPPED + escalation flag
├── tools/
│   ├── base.py               BaseTool, ToolResult, ToolRegistry (singleton)
│   ├── log_tool.py           Parse errors, extract severity
│   ├── email_tool.py         Generate draft email response
│   ├── webhook_tool.py       Send HTTP notification
│   ├── database_tool.py      Query sample incident/service records
│   ├── slack_tool.py         Slack incoming webhook notifications
│   └── pagerduty_tool.py     PagerDuty incident creation/acknowledgment
├── workers/
│   ├── celery_app.py         Celery config + queue routing + worker_process_init (tools, OTel, NullPool)
│   └── tasks.py              execute_workflow_task, dead_letter_task
├── db/
│   ├── models.py             4 ORM tables
│   ├── session.py            AsyncSession factory
│   └── schemas.py            Pydantic request/response models
├── services/
│   ├── llm_service.py        OpenAI gateway — completion + tool-call + cost estimation
│   ├── prometheus_service.py Prometheus counter/histogram definitions
│   ├── telemetry_service.py  OpenTelemetry setup + span helpers
│   ├── workflow_service.py   DB CRUD for runs/steps/traces
│   ├── logging_service.py    Structured JSON logging (structlog)
│   └── metrics_service.py    Aggregate metrics from DB
└── utils/
    ├── enums.py              InputType, RunStatus, StepStatus, ToolName
    ├── exceptions.py         Typed exceptions per failure mode
    └── helpers.py            generate_run_id, utcnow, ms_since
scripts/
├── eval.py                   Poll workflow status for 20 triage examples
└── eval_baseline.py          Check single-prompt JSON responses on the same inputs
tests/                        82 tests — tools, agents, API, orchestrator, tasks, migrations, auth
alembic/versions/             Schema migrations (initial + cost/user columns)
grafana/                      Provisioned dashboards + Prometheus datasource
```

---

## Database Schema

```
workflow_runs              workflow_steps
─────────────              ──────────────
id (PK)                    id (PK)
input_type                 run_id (FK)
raw_input                  step_name
status                     step_order
priority                   status
user_id        ← auth      input_data  (JSON)
created_at                 output_data (JSON)
updated_at                 error_message
final_output               started_at
                           completed_at

tool_calls                 llm_traces
──────────                 ──────────
id (PK)                    id (PK)
run_id (FK)                run_id (FK)
step_id (FK)               agent_name
tool_name                  model_name
arguments  (JSON)          tokens_in
result     (JSON)          tokens_out
success                    estimated_cost_usd  ← cost
latency_ms                 latency_ms
```

---

## API Reference

### Authentication

All endpoints (except `/health` and `POST /auth/token`) require one of:
- `Authorization: Bearer <jwt>` — obtain via `POST /auth/token`
- `X-API-Key: <key>` — set via the `API_KEYS` env var (comma-separated)

```bash
# Get a short-lived JWT from your API key
curl -X POST http://localhost:8000/auth/token \
  -H "X-API-Key: dev-key-changeme"
# → {"access_token": "eyJ...", "token_type": "bearer"}
```

### Endpoints

| Method | Endpoint | Description | Auth | Response |
|---|---|---|---|---|
| `POST` | `/auth/token` | Exchange API key for JWT | API key | `200` + JWT |
| `POST` | `/workflows/submit` | Submit a triage job | Required | `202` + `run_id` |
| `GET` | `/workflows/review-queue` | List runs awaiting human review | Required | `200` |
| `GET` | `/workflows/{run_id}` | Get run status + final output | Required | `200` |
| `GET` | `/workflows/{run_id}/steps` | Step-by-step execution trace | Required | `200` |
| `GET` | `/workflows/{run_id}/stream` | Live SSE progress stream | Required | `text/event-stream` |
| `POST` | `/workflows/{run_id}/retry` | Requeue a failed/dead-letter run | Required | `202` |
| `POST` | `/workflows/{run_id}/approve` | Approve a needs_review run | Required | `202` |
| `GET` | `/health` | Liveness check | None | `200` |
| `GET` | `/metrics` | Aggregated DB metrics | Required | `200` |
| `GET` | `/metrics/prometheus` | Prometheus scrape endpoint | Required | `text/plain` |

### Submit a workflow

```bash
TOKEN=$(curl -s -X POST http://localhost:8000/auth/token \
  -H "X-API-Key: dev-key-changeme" | jq -r .access_token)

curl -X POST http://localhost:8000/workflows/submit \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "input_type": "log",
    "raw_input": "2026-03-21 03:14:00 ERROR DB connection timeout\n2026-03-21 03:14:01 ERROR Retry failed after 3 attempts",
    "priority": 2
  }'
```

```json
{
  "run_id": "run_a3f9c12b8e01",
  "status": "queued",
  "input_type": "log",
  "priority": 2,
  "user_id": "key:dev-key-ch",
  "created_at": "2026-03-21T03:14:05Z",
  "updated_at": "2026-03-21T03:14:05Z",
  "final_output": null
}
```

### Stream live progress

```bash
curl -N -H "Authorization: Bearer $TOKEN" \
  http://localhost:8000/workflows/run_a3f9c12b8e01/stream
```

```
event: connected
data: {"run_id": "run_a3f9c12b8e01"}

event: status_changed
data: {"status": "running"}

event: step_completed
data: {"step_name": "analyze_logs", "summary": "Found 2 critical errors..."}

event: step_completed
data: {"step_name": "notify_oncall", "summary": "PagerDuty incident P-12345 created"}

event: status_changed
data: {"status": "completed"}

event: done
data: {"status": "completed"}
```

### Human review flow

When the classifier's confidence score falls below the configured threshold (default: 0.65), the run is held for review instead of executing automatically:

```bash
# See what's waiting for review
curl -H "Authorization: Bearer $TOKEN" \
  http://localhost:8000/workflows/review-queue

# Approve a run (bypasses confidence gate, re-enqueues for full execution)
curl -X POST -H "Authorization: Bearer $TOKEN" \
  http://localhost:8000/workflows/run_a3f9c12b8e01/approve
```

### Check metrics

```bash
curl -H "Authorization: Bearer $TOKEN" http://localhost:8000/metrics
```

The values below illustrate the [metrics response](app/services/metrics_service.py). `success_rate` measures the share of all runs that completed. `avg_latency_ms` measures the mean duration of one LLM call. `total_cost_usd` sums the estimated model costs across all traces.

```json
{
  "total_runs": 142,
  "completed_runs": 128,
  "failed_runs": 9,
  "success_rate": 0.9014,
  "avg_latency_ms": 3240.5,
  "total_tokens_in": 187430,
  "total_tokens_out": 94210,
  "total_cost_usd": 1.24,
  "failure_breakdown": {
    "by_status": {"failed": 7, "dead_letter": 2},
    "by_tool": {"webhook": 4, "database_query": 2}
  }
}
```

---

## Fault Tolerance

```
Tool failure
  └── executor.py: retry 3× with exponential backoff (1s → 2s → 4s)
        └── on exhaustion: FallbackAgent generates safe response, step → SKIPPED
              └── run can still COMPLETE if remaining steps succeed

Worker crash / OOM / timeout
  └── Celery: retry 3× with 30s delay (separate from tool retries)
        └── on exhaustion: dead_letter_task fires, run → DEAD_LETTER

LLM returns no tool call (end_turn instead of tool_use)
  └── BaseAgent: retry up to 2× before raising LLMResponseError
        └── FallbackAgent invoked, step → SKIPPED, run can still COMPLETE

Low classifier confidence
  └── run → NEEDS_REVIEW, execution halted
        └── human approves via POST /{id}/approve → re-enqueues with skip_confidence_check=True

Retry a dead-letter run
  └── POST /workflows/{run_id}/retry → resets run, requeues from scratch
```

---

## Observability

### Prometheus + Grafana

Metrics are exposed at `GET /metrics/prometheus` and scraped every 15 seconds. The provisioned Grafana dashboard (auto-loaded on startup) shows:

- Workflow submission rate by input type
- Completion rate by status
- LLM cost per hour (by model and agent)
- Token throughput (input/output)
- Workflow duration p50/p95
- LLM call rate by agent

```bash
open http://localhost:3000   # Grafana (admin/admin)
open http://localhost:9090   # Prometheus
```

### Distributed tracing (Jaeger)

Every workflow run is traced end-to-end with OpenTelemetry. The `ai-workflow-orchestrator` service emits spans for classification, planning, and each execution step.

```bash
open http://localhost:16686  # Jaeger UI
```

### Structured logs

All components emit JSON via `structlog`. Fields include `run_id`, `step_name`, `agent`, `latency_ms`, and error context. Forward to Datadog, Grafana Loki, or any log aggregator.

---

## Local Setup

**Requirements:** Docker, Docker Compose, an OpenAI API key.

```bash
# 1. Clone and configure
cp .env.example .env
# Edit .env — set OPENAI_API_KEY and API_KEYS at minimum

# 2. Start the full stack
docker-compose up --build

# 3. Run the evaluation harness (optional, requires live stack)
python scripts/eval.py
```

The API container runs `alembic upgrade head` automatically on startup — no manual migration step needed.

**Run tests (no Docker needed):**

```bash
pip install -r requirements.txt
pytest tests/ -v
# 82 tests — tools, agents, API, orchestrator, Celery tasks, migrations, auth
```

---

## Evaluation Harness

Install the Python dependencies with `pip install -r requirements.txt`. Start the local stack for the workflow check. The baseline calls the model directly and reads `OPENAI_API_KEY` from your shell. Both checks can incur API charges.

The workflow script prints the final status and run ID for each example, plus completion rates by input type. It submits the entire batch before polling one run at a time. The timer starts when polling begins for each run, so a workflow may have finished before its timer started.

```bash
# Against local Docker stack
python scripts/eval.py

# Against a different host
EVAL_HOST=http://my-host:8000 EVAL_API_KEY=my-key python scripts/eval.py

# Shorter timeout for CI
EVAL_TIMEOUT=60 python scripts/eval.py

# Single-prompt JSON checks using OPENAI_API_KEY from the environment
python scripts/eval_baseline.py
```

**For a comparable benchmark**, score both outputs against the same expected action for each case. Measure elapsed time from submission through completion, group model usage by run ID, and record the model versions, cache settings, and retry counts. Publish the per-case results alongside any aggregate figures.

---

## Tradeoffs

**Static plan vs. dynamic re-planning**
The planner generates the full execution plan before steps run, which keeps runs auditable and deterministic. The `RePlannerAgent` can adjust the plan between steps when a step's output reveals a better path, but the core sequence remains planner-driven. Fully dynamic planning (where any step can rewrite everything) would reduce predictability in a production system.

**Redis + Postgres dual-store**
Redis handles the hot path (status checks, SSE streaming context). Postgres is the source of truth for history, metrics, and cost attribution. The consistency window — if a worker crashes between writing Redis and Postgres, states can briefly diverge — is closed by the `GET /{run_id}` endpoint, which syncs from Redis on read.

**`asyncio.run()` in Celery tasks**
Celery Prefork workers are synchronous by default. Each task creates a fresh event loop via `asyncio.run()`, which means cached async clients (Redis, asyncpg) from a previous loop can't be reused. The worker uses `NullPool` for SQLAlchemy (a new connection per session) and resets the Redis client singleton before each task, eliminating the "Future attached to a different loop" class of errors entirely.

**Model routing**

The default configuration uses `gpt-4o-mini` for classification and planning and `gpt-4o` for execution. To evaluate the tradeoff, run the same cases with the same model for both stages, then repeat with routing enabled. Compare token costs and review the actions each configuration recommends.

---

## Limitations

- **Coverage.** The 20 examples exercise three triage workflows. Add representative cases from your own domain before making deployment decisions.
- **Latency and cost.** Queue time, model calls, cache hits and retries vary by plan. The dashboard reports average LLM call duration and estimated aggregate model cost across runs.
- **Replan loop is bounded, not unlimited.** Max replan depth is 2 by default (`MAX_REPLAN_DEPTH`). Deep chains of uncertainty are not handled — the orchestrator will complete with partial steps rather than loop indefinitely.
- **Tool behavior.** [Database lookups](app/tools/database_tool.py) use sample records and [email](app/tools/email_tool.py) stops at a draft. [Slack](app/tools/slack_tool.py) and [PagerDuty](app/tools/pagerduty_tool.py) can send real requests. The [webhook tool](app/tools/webhook_tool.py) can return a simulated success on an exception. Check for `response_body.status == "simulated"` before treating a notification as delivered.
- **Confidence threshold needs domain tuning.** The default 0.65 threshold for human review is a starting point, not a universal value. Tune it for your classification distribution.
- **No streaming output.** The SSE endpoint streams status changes and step events, but the final LLM output within a step is not token-streamed.
- **Single-tenant by default.** `user_id` is tracked per run, but there's no tenant isolation at the queue or data layer. Multi-tenant deployments need additional work.

---

## Why not just use X?

This comes up immediately. The honest answers:

| Alternative | When it's better | When this is better |
|-------------|-----------------|---------------------|
| **Single-shot GPT-4o** | When a single response is enough | When you need retries, multi-step execution, tool calls, or audit trails |
| **LangChain / LangGraph** | Rich ecosystem, many integrations, graph-based flows | When you want async distributed workers, Celery priority queues, and Postgres/Redis persistence without framework lock-in |
| **AutoGen / CrewAI** | Multi-agent conversation loops, collaborative agents | When you want a deterministic plan-then-execute model with explicit step records, not emergent agent dialogue |
| **Temporal / Conductor** | When you need durable workflows across services and languages | When the scope is LLM-driven triage on a Python and Celery stack |
| **Plain Celery tasks** | Maximum control, no LLM overhead, known inputs | When you need dynamic classification, LLM-generated plans, or mid-run replanning based on step outputs |

The core reason to use this over the alternatives: you want **async distributed execution** + **LLM-driven planning** + **per-run cost/trace/step auditability** without pulling in a large framework or learning a new workflow DSL.

---

## Database Migrations

This project uses [Alembic](https://alembic.sqlalchemy.org/) for all schema changes. `Base.metadata.create_all()` is intentionally absent from production code; the Docker Compose setup runs migrations on API startup.

**Apply pending migrations:**
```bash
# Inside the running container
docker-compose exec api alembic upgrade head

# Or directly (with DATABASE_URL set)
alembic upgrade head
```

**Generate a migration after changing a model:**
```bash
alembic revision --autogenerate -m "add_column_x_to_workflow_runs"
# Review the generated file in alembic/versions/ before applying
alembic upgrade head
```

**Roll back:**
```bash
alembic downgrade -1       # one step back
alembic downgrade base     # empty schema
```

**Inspect state:**
```bash
alembic current
alembic history --verbose
```

**Stamp an existing database** (if it was bootstrapped outside Alembic):
```bash
alembic stamp head
```

---

## Production Deployment

### Scaling Celery workers

Each worker handles 4 concurrent tasks (`--concurrency=4`). Scale horizontally by running additional worker containers:

```bash
celery -A app.workers.celery_app worker \
  --loglevel=info \
  -Q workflows,retries,dead_letter \
  --concurrency=8 \
  --hostname=worker2@%h
```

Monitor the dead-letter queue:
```bash
celery -A app.workers.celery_app inspect active_queues
```

### Redis persistence

Enable AOF so run state survives a Redis restart:
```yaml
# docker-compose.yml
redis:
  image: redis:7-alpine
  command: redis-server --appendonly yes
```

### Key environment variables

| Variable | Required | Default | Description |
|---|---|---|---|
| `OPENAI_API_KEY` | Yes | — | OpenAI API key |
| `DATABASE_URL` | Yes | — | `postgresql+asyncpg://...` |
| `REDIS_URL` | Yes | — | `redis://...` |
| `API_KEYS` | Yes | — | Comma-separated valid API keys |
| `JWT_SECRET` | Yes | — | Secret for signing JWTs |
| `CONFIDENCE_THRESHOLD` | No | `0.65` | Below this score, runs go to needs_review |
| `LLM_MODEL_FAST` | No | `gpt-4o-mini` | Model for classify/plan/replan/fallback |
| `LLM_MODEL_STRONG` | No | `gpt-4o` | Model for execution steps |
| `APP_ENV` | No | `development` | Set to `production` in prod |
| `MAX_TOOL_RETRIES` | No | `3` | Per-step tool retry limit |
| `MAX_CELERY_RETRIES` | No | `3` | Celery task retry limit |
| `STEP_TIMEOUT_SECONDS` | No | `60` | Per-step execution timeout |
| `OTEL_ENABLED` | No | `false` | Enable OpenTelemetry tracing |
| `OTLP_ENDPOINT` | No | — | OTLP HTTP collector (e.g. Jaeger) |

---

## Developer Guide

### Adding a new workflow type (no code)

Edit `workflows.yml` and add entries under `input_types`, `routes`, and `tools`. The classifier, planner, and router all read from this file — no Python changes needed.

### Adding a new Tool (code path)

```python
from app.tools.base import BaseTool, ToolResult
from pydantic import BaseModel


class MyToolInput(BaseModel):
    target: str
    message: str


class MyTool(BaseTool):
    name = "my_tool"
    description = "Send a message to a target system."
    input_schema = MyToolInput

    async def execute(self, arguments: dict) -> ToolResult:
        validated = MyToolInput(**arguments)
        # ... do the work
        return ToolResult(
            tool_name=self.name,
            success=True,
            output={"sent": True, "target": validated.target},
            latency_ms=50,
        )
```

2. Register in `app/main.py` inside `register_tools()` and mirror the registration in `app/workers/celery_app.py` inside `on_worker_process_init`.

3. Add the tool name to `ToolName` in `app/utils/enums.py`.

4. Add the tool to `workflows.yml` under `tools:` so the PlannerAgent can suggest it and add it to any routes you want.

5. Write tests in `tests/test_tools.py` following the `TestLogAnalysisTool` pattern.

### Adding a new Agent

1. Create `app/agents/my_agent.py` extending `BaseAgent`.
2. Implement: `agent_name`, `model` (property), `build_system_prompt()`, `build_messages()`, `get_output_tool_definition()`, `parse_tool_call()`.
3. Define a Pydantic output model matching the tool's JSON schema — Pydantic validates every response automatically.
4. Wire the agent into `orchestrator.py` or `executor.py`.
5. Write tests following `TestClassifierAgent` — mock `app.agents.base_agent.llm_service.complete_with_tools`.

### Running tests

```bash
pytest tests/ -v                       # All 82 tests
pytest tests/test_agents.py -v         # Agent unit tests + failure injection
pytest tests/test_api.py -v            # API route tests + metrics
pytest tests/test_tasks.py -v          # Celery retry/dead-letter logic
pytest tests/test_migrations.py -v     # Alembic upgrade/downgrade on SQLite
pytest tests/test_auth.py -v           # JWT + API key auth
pytest tests/test_replanner.py -v      # Re-planning mid-run
pytest tests/test_telemetry.py -v      # OTel span helpers
```

---

## Troubleshooting

**`asyncpg.exceptions.InvalidPasswordError` on startup**
The `DATABASE_URL` credentials don't match the Postgres container. Default: `postgresql+asyncpg://postgres:postgres@localhost:5433/workflow_db`. Check `POSTGRES_USER` and `POSTGRES_PASSWORD` in `docker-compose.yml`.

**`celery.exceptions.OperationalError: Cannot connect to redis`**
Inside Docker Compose, use the service hostname (`redis`), not `localhost`. Check `CELERY_BROKER_URL`.

**Workflow stuck in `queued` status**
The Celery worker isn't running or isn't consuming from the `workflows` queue:
```bash
docker-compose logs worker
celery -A app.workers.celery_app inspect ping
```

**Run stuck in `needs_review` status**
The classifier confidence was below the threshold. Either approve it via the API or lower `CONFIDENCE_THRESHOLD` in `.env`.

**Run in `dead_letter` status**
All 3 Celery retries were exhausted. Inspect which step failed, then resubmit:
```bash
curl -H "Authorization: Bearer $TOKEN" http://localhost:8000/workflows/{run_id}/steps
curl -X POST -H "Authorization: Bearer $TOKEN" http://localhost:8000/workflows/{run_id}/retry
```

**`LLMResponseError` in logs**
The OpenAI API returned `end_turn` instead of a `tool_use` call. Common causes: context window exceeded, rate limiting, or invalid API key. `BaseAgent` retries automatically up to 2 times; if all retries fail, `FallbackAgent` activates and the step is marked `SKIPPED` with `should_escalate: true`.

**`alembic upgrade head` fails with "relation already exists"**
The database was bootstrapped outside Alembic (e.g., via `create_all` in dev). Tell Alembic the DB is already current:
```bash
alembic stamp head
```

**Grafana shows "No data"**
Prometheus hasn't scraped any metrics yet. Submit a few workflows and wait ~30 seconds. Verify the scrape target is up at `http://localhost:9090/targets`.

---

## Contributing

Contributions are welcome. The most valuable areas:

| Area | What's needed |
|------|--------------|
| **New tools** | GitHub, Jira, Linear, OpsGenie, email-send, S3 integrations |
| **Custom workflow types** | Add an example `workflows.yml` for your domain |
| **Eval cases** | More diverse test cases in `scripts/eval.py` |
| **Benchmark improvements** | A shared scoring rubric and per-case results for both scripts |
| **Bug reports** | Open an issue with your stack trace and run ID |

**Quick contribution guide:**
1. Fork → branch → implement → test (`pytest tests/`) → PR
2. For new tools: follow the `BaseTool` pattern in `app/tools/base.py`, add tests in `tests/test_tools.py`
3. For new workflow types: just edit `workflows.yml` — no code review needed for config changes

**License:** MIT
