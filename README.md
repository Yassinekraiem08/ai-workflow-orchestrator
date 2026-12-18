# AI Workflow Orchestrator

[Try the sandbox](https://ai-workflow-orchestrator.vercel.app/) · [Explore the results](https://ai-workflow-orchestrator.vercel.app/#benchmarks) · [API reference](docs/reference.md) · [Run locally](#run-locally)

A workflow can finish even if nobody receives the alert. I built this project to see what happens between an AI agent proposing an action and a worker carrying it out.

## Try a lost response

Open **Checkout outage**, select **Response lost** and click **Approve & simulate**. The worker cannot tell whether the receiver acted. It records the outcome as `unknown` and stops. Compare that with **Connection failure, then recovery**, where the worker can safely retry because the connection never opened.

The [Next.js sandbox](demo/) replays recorded Python test outcomes. Four sample plans work without a key. **Try your own input** sends synthetic text to a live model through Vercel AI Gateway. You can revise or decline a proposal. The sandbox cannot page anyone, send emails or issue refunds.

[![Checkout incident awaiting approval, with a connection failure selected for simulation](docs/sandbox.png)](https://ai-workflow-orchestrator.vercel.app/)

## How the Python service works

- **Plan.** FastAPI stores a ticket, email or log in PostgreSQL and queues a Celery job. The [orchestrator](app/core/orchestrator.py) classifies the input, creates steps and can revise the plan as new evidence arrives. Redis supplies progress events.
- **Review.** The worker pauses before a webhook, Slack message or PagerDuty action. [Approval](docs/reference.md#human-review) covers one step, its arguments and its configured destination. Another action needs another decision.
- **Execute.** The [executor](app/core/executor.py) reserves a database row before sending. Repeated attempts in the same run reuse the receipt for that tool, destination and payload. A crash can leave the result unknown. A different run or changed payload can send again.

## What I measured

| Check | Result | Evidence |
| --- | --- | --- |
| Network failures, recovery, duplicate actions and approvals | 50/50 expected outcomes on controlled inputs | [Cases and receipts](benchmarks/) |
| Two PostgreSQL sessions racing to send the same action | One request reached the mock receiver | [Concurrency test](tests/test_postgres_delivery.py) |
| Live AI triage on 50 synthetic requests | 39/50 acceptable actions, 43/50 priorities and 18/50 matches across all three fields | [Inputs, scoring and timing](benchmarks/triage/) |

The [old webhook](benchmarks/baseline.json) reported HTTP 200 after a read timeout. The [same fault](benchmarks/timeout_probe.py) now yields no status code and no automatic resend. The executor recovered in all six cases where the connection eventually succeeded. It suppressed all six same-action replays. Those checks use simulated responses. They measure failure handling, not real-world delivery rates.

**What went wrong with triage?** The model called 39 requests logs. Only 17 were logs. The sandbox now lets a reviewer supply the input type, as the Python API already does. With that field known, priority and action agreed with the labels in 36/50 cases. This is a second reading of the same predictions. The first four inputs also appeared in a failed formatting check. On the other 46, the model got all three fields right 18 times.

Median model response time through the gateway was **938 ms**. The 95th percentile was **5,351 ms**. [Inspect the individual misses](demo/lib/run.json) or [replay the scoring](benchmarks/triage/replay.mjs).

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

The [PostgreSQL race test](benchmarks/README.md#separate-postgresql-concurrency-test) is opt-in. To run the full API and worker, copy `.env.example` to `.env`, set `OPENAI_API_KEY`, a random `API_KEYS` value and a separate random `JWT_SECRET`, then run `docker compose up --build`. Open [Swagger UI](http://localhost:8000/docs) and submit an [example](examples/). Live model calls can cost money. Leave notification settings empty unless you control the test integrations.

Upgrading an existing database? [Review the identity changes](docs/reference.md#api) before switching keys. Older tokens and ambiguous ownership records require attention.
