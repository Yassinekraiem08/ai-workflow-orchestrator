# Reading a workflow trace

These are illustrative traces from an earlier version. They show what a plan or generated summary can say. The incident IDs, notifications, timestamps and refund language are examples. They provide no evidence of a real delivery or payment.

| Scenario | Request | Trace | What to inspect |
| --- | --- | --- | --- |
| Database connection pool exhaustion | [Input](log_incident/input.json) | [Steps](log_incident/trace.json) | Which new finding prompted a change to the plan? |
| Checkout returning HTTP 503 | [Input](ticket_escalation/input.json) | [Steps](ticket_escalation/trace.json) | Which steps propose a page or Slack notification? What receipt would confirm acceptance? |
| Duplicate charge | [Input](email_response/input.json) | [Steps](email_response/trace.json) | The draft promises a refund. The [email tool](../app/tools/email_tool.py) cannot send a message or move money. |

## Run a case

Start the [local service](../README.md) and substitute an input file above in the submission command. Use a test environment. The model may choose different tools or wording. [Incident lookups](../app/tools/database_tool.py) search sample records.

Each Slack, PagerDuty or webhook action pauses for [review](../docs/reference.md#human-review). Leave the integration settings empty to block delivery. With a configured destination, approval can send a real request. Check the step's [receipt](../docs/reference.md#recovery) before drawing conclusions from the summary.

The [public sandbox](https://ai-workflow-orchestrator.vercel.app/) offers optional AI triage and simulates actions. For a reproducible test without model calls, run the [offline delivery suite](../benchmarks/README.md).
