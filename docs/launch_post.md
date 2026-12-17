# Launch Posts

## LinkedIn Post

---

What should happen when an incident triage tool fails halfway through a run? I built an open-source workflow orchestrator to explore when to retry, adjust the plan, or ask a human for help.

**How it works**

- Classifies incoming work (logs, tickets, emails) with a confidence score
- Plans a multi-step execution strategy
- Parses logs, looks up sample incidents, and drafts email responses
- Dynamically replans mid-run when a step reveals something unexpected
- Routes low-confidence cases to a human review queue instead of guessing
- Retries individual tool calls separately from Celery tasks and records failed steps

The evaluation uses 20 logs, emails, and support tickets. A run can finish even if a tool failed and the workflow skipped a step. That makes the step history as useful as the final status when debugging a run.

**Stack**

FastAPI · Celery · Redis · PostgreSQL · OpenTelemetry · Prometheus · Grafana · Docker Compose · AWS ECS Fargate

[Demo](https://ai-workflow-orchestrator.vercel.app) · [GitHub](https://github.com/Yassinekraiem08/ai-workflow-orchestrator)

You can configure new routes in YAML and reuse existing tools. I’d welcome examples of incidents where you’d want a human to take over.

#AI #MLEngineering #OpenSource #LLM #AgentSystems

---

## Hacker News — Show HN

**Show HN: Open-source incident triage with retries, replanning, and human review**

Hi HN,

I built a workflow engine for logs, emails, and support tickets. The design question was how much of a triage plan should survive a failed step.

Take a payment service returning HTTP 503 after a deploy. The classifier assigns a severity and confidence score. A low score sends the case to a human. Otherwise the planner can schedule log analysis, look up a similar incident, and propose an alert. The replanner can revise the remaining steps as results arrive.

**Failure handling**

- Tool exceptions can trigger up to three attempts with backoff before the fallback agent handles the step.
- Failed tasks → Celery retries → dead-letter queue
- Low confidence → human review before execution

**Architecture**

- FastAPI + Celery + Redis (async distributed execution, priority queues)
- PostgreSQL (persistent run/step/cost/trace records)
- OpenTelemetry, Jaeger, Prometheus and Grafana for traces and metrics
- Docker Compose for local development and AWS ECS Fargate deployment configuration
- gpt-4o-mini for classify/plan/replan, gpt-4o for execution

**Evaluation**

The repo includes 20 cases across seven logs, seven emails, and six support tickets. `scripts/eval.py` checks workflow completion. `scripts/eval_baseline.py` checks the input type and required text fields in a single JSON response. I’m interested in how to score whether the suggested action would actually resolve each case.

**Limitations**

- Database queries use sample records. Email responses stay in draft form.
- Slack and PagerDuty can send real requests. A webhook exception can produce a simulated success, so check the tool output before assuming an alert was delivered.
- Replanning has a configurable depth limit.

[Demo](https://ai-workflow-orchestrator.vercel.app) · [GitHub](https://github.com/Yassinekraiem08/ai-workflow-orchestrator)

Would especially love feedback on the replanning loop, confidence thresholds, and how this would fit into real on-call workflows.

---

## Reddit (r/MachineLearning or r/LocalLLaMA)

**I built an open-source incident triage engine with retries, replanning, and human review**

The interesting part was deciding how to handle four situations.

- Low classifier confidence → human review queue
- Tool exceptions can trigger up to three attempts with backoff.
- Unexpected step output → RePlannerAgent injects new steps mid-run
- Failed task → Celery retries → dead-letter queue

I used FastAPI, Celery, Redis, PostgreSQL, OpenTelemetry, Prometheus, GPT-4o and GPT-4o-mini. YAML routes let you combine existing tools for new workflows.

The repo includes 20 triage examples. The harness records which workflows finish. I’d like to hear how others score the recommended action when several responses could be reasonable.

[Demo](https://ai-workflow-orchestrator.vercel.app) · [GitHub](https://github.com/Yassinekraiem08/ai-workflow-orchestrator)

Happy to discuss architecture tradeoffs.
