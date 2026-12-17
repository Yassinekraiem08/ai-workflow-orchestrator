# AI Workflow Orchestrator

A FastAPI service that turns a log, email or support ticket into a sequence of tool calls. Celery workers execute the plan, revise it as evidence comes in and pause uncertain cases for human review.

[Example traces](examples/) · [API and architecture](docs/reference.md) · [Worker design](docs/writeup.md) · [Dashboard](https://ai-workflow-orchestrator.vercel.app)

## Follow one incident

In the [connection pool example](examples/log_incident/input.json), all 20 database connections are in use. Two workers time out and 847 tasks back up. Follow the [step trace](examples/log_incident/trace.json) to see how the plan changes after log analysis, then compare the proposed actions with the tools the worker actually called.

I built this to make a practical debugging question easier to answer. When a workflow finishes, which steps actually worked?

## Run locally

Use Docker Compose and an OpenAI API key. Live runs can incur model charges. Use synthetic inputs and test destinations because notification tools can make real HTTP requests.

```bash
git clone https://github.com/Yassinekraiem08/ai-workflow-orchestrator.git
cd ai-workflow-orchestrator
cp .env.example .env
```

Set `OPENAI_API_KEY`, one local `API_KEYS` value and a random `JWT_SECRET` in `.env`. The API runs database migrations on startup.

```bash
docker compose up --build -d
docker compose logs -f api
```

Once the API starts, press Ctrl+C to leave the logs. Open [Swagger UI](http://localhost:8000/docs) or submit the [duplicate-charge email](examples/email_response/input.json) from the repository root. This example uses Bash and Python 3.

```bash
read -rsp "Local API key: " API_KEY
echo
BASE=http://localhost:8000
RUN_ID=$(curl -fsS "$BASE/workflows/submit" \
  -H "X-API-Key: $API_KEY" -H "Content-Type: application/json" \
  --data-binary @examples/email_response/input.json | \
  python3 -c 'import json, sys; print(json.load(sys.stdin)["run_id"])')
echo "$RUN_ID"
curl -fNsS -H "X-API-Key: $API_KEY" "$BASE/workflows/$RUN_ID/stream"
curl -fsS -H "X-API-Key: $API_KEY" "$BASE/workflows/$RUN_ID/steps"
```

The email tool only drafts a reply. It cannot send mail or issue a refund. A run in `needs_review` waits for [operator approval](docs/reference.md#human-review). Stop the stack with `docker compose down`.

## What the evaluation measures

The [original local run](https://github.com/Yassinekraiem08/ai-workflow-orchestrator/blob/6bf8076298284db570b3b3295de3302de146e95d/README.md#L505-L522) recorded **19 of 20 workflows completed**. A run can finish after skipping a step. The report did not check whether each action resolved the incident.

The [workflow script](scripts/eval.py) checks terminal status. The [single-prompt baseline](scripts/eval_baseline.py) checks JSON fields. Their pass rates measure different outcomes. See [evaluation details](docs/reference.md#evaluation) for the test cases and timing limits.

## Read the code

- [Orchestrator](app/core/orchestrator.py) manages classification, review, planning and replanning.
- [Executor](app/core/executor.py) handles individual tools and fallback. [Celery tasks](app/workers/tasks.py) handle retries for the whole run.
- [Redis state](app/core/state_manager.py) feeds live updates. [PostgreSQL tables](app/db/models.py) retain run history, tool results and model traces.

[Tests](docs/reference.md#tests) · [Limitations](docs/reference.md#limitations) · [AWS deployment](docs/aws-deployment.md) · [MIT license](LICENSE)
