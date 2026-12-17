# Reading a workflow trace

Start with a request, then compare the final summary with the steps that produced it. These JSON files illustrate possible runs. A new model call can choose different tools or wording.

| Scenario | Request | Trace | What to check |
| --- | --- | --- | --- |
| Database connection pool exhaustion | [Input](log_incident/input.json) | [Steps](log_incident/trace.json) | Where did the worker revise its plan? |
| Checkout returning HTTP 503 | [Input](ticket_escalation/input.json) | [Steps](ticket_escalation/trace.json) | Which notifications did the plan ask for, and what would establish delivery? |
| Duplicate charge | [Input](email_response/input.json) | [Steps](email_response/trace.json) | The draft promises a refund. The email tool has no payment integration. |

## Run a case

Follow the [local setup](../README.md#run-locally) and substitute the desired input file in the submission command. Run it from the repository root.

Use a test environment. The [incident database](../app/tools/database_tool.py) uses sample records. The [email tool](../app/tools/email_tool.py) produces a draft. Slack, PagerDuty and webhook actions can reach external services. Check [tool behavior](../docs/reference.md#limitations) before replaying an incident.
