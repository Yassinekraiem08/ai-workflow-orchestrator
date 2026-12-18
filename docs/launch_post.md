# Launch drafts

## LinkedIn

If a webhook times out, did the alert go through?

My first version of AI Workflow Orchestrator had a bad answer. It turned a connection error into a simulated HTTP 200. I replaced that fallback with a receipt that distinguishes requests a service accepted, rejected or never received. If the worker loses the response, it records the outcome as unknown and stops.

The worker also pauses before sending. A reviewer sees the proposed action and payload. If the planner adds another notification later, that action needs a separate decision.

I tested this with [50 offline scenarios](../benchmarks/README.md), including lost receipts, repeated tasks and declined requests. The [public sandbox](https://ai-workflow-orchestrator.vercel.app/) lets you try triage and simulate a failure without paging anyone.

[Source and setup](https://github.com/Yassinekraiem08/ai-workflow-orchestrator)

## Show HN

**Show HN — An incident triage worker that pauses before sending an alert**

I built a FastAPI and Celery service for logs, support tickets and customer emails. The interesting part was deciding what survives a worker restart.

Before making an outbound request, the worker reserves a PostgreSQL row for that run, destination, tool and payload. If a task repeats, it reuses the recorded outcome. If the worker dies between the send and the response, the record can stay unknown. That means a human may have to check the receiving system, even when the first request never arrived.

One approval covers one proposed step. The worker resumes the stored plan, including any steps inserted by replanning. It stops again before the next notification.

[Try the sandbox](https://ai-workflow-orchestrator.vercel.app/) · [Read the code](https://github.com/Yassinekraiem08/ai-workflow-orchestrator) · [Inspect the failure cases](https://github.com/Yassinekraiem08/ai-workflow-orchestrator/tree/main/benchmarks)

The Next.js sandbox offers optional free-model triage and simulates actions. The Python worker runs separately. The offline checks use mock HTTP and SQLite, so I would still want to test real worker crashes and concurrent PostgreSQL transactions.

## Reddit

**When should an incident triage worker retry a notification?**

I tested two failures in a [workflow orchestrator](https://github.com/Yassinekraiem08/ai-workflow-orchestrator). A failed connection gets a bounded retry. A read timeout leaves an unknown result because the receiver may already have processed the request. A repeated task for that same action finds the original record and stops.

The [sandbox](https://ai-workflow-orchestrator.vercel.app/) simulates outbound actions. The [offline suite](https://github.com/Yassinekraiem08/ai-workflow-orchestrator/tree/main/benchmarks) checks the requests the worker actually tried to make against a mock transport.

For anyone who has operated a similar system, how do you reconcile uncertain sends when the receiver has no lookup API?
