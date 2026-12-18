# Notification reliability

When a receiver stops responding, a retry can send a second alert. The [original webhook](https://github.com/Yassinekraiem08/ai-workflow-orchestrator/blob/3a35f4e5ade668e5b335488789103f9c5048032f/app/tools/webhook_tool.py#L63-L75) treated a read timeout as a [simulated HTTP 200](baseline.json). The [same probe](timeout_probe.py) now returns `success=false`, delivery `unknown` and no status code. The receiver may already have acted.

## Additional experiments

- [200 more fault cases and 10,000 same-action replays](reliability/) test retry budgets, simultaneous requests and ambiguous receipts.
- [Four process crashes](crash/) exercise publication, abandoned workers and an interrupted webhook.
- [Queue throughput](../load_tests/) and [model triage](triage/) use separate workloads. Neither contributes to the delivery pass counts.

## Original 50 cases

[50 fixed scenarios](cases.json) · [Recorded run](results.json) · [Scorer](run.py)

| Group | Passed | What the check requires |
| --- | ---: | --- |
| Delivery | 24/24 | Validate the destination and payload, reject missing configuration and negative acknowledgments, distinguish ambiguous sends from confirmed acceptance. |
| Recovery | 12/12 | Six transient failures recover, three exhaust the retry budget, and three stop on a rejection or an uncertain send. |
| Replay | 8/8 | Six repeated actions make no second request. A changed payload and a separate run each produce a new request. |
| Approval | 6/6 | Wait before sending. Resume three approved actions, keep confidence approval separate, pause on a second action and fail a run after a lost receipt. |

A pass means the observed outcome and attempt count match the contract. A correct refusal or failure counts as a pass. HTTP acceptance only establishes that the receiver acknowledged the request.

The cases were written against the intended behavior before the first run. The runner checks their SHA-256 and exits nonzero on any mismatch. These are repository-authored regression checks. They do not estimate model accuracy, real delivery rates or performance under concurrent production traffic.

## Run locally

Use Python 3.12, SQLite 3.35 or newer and the repository [dependencies](../requirements.txt). From the repository root run

```bash
python -m benchmarks.run
python -m pytest tests/test_benchmark.py -q
```

Add `--save` to the first command to replace the timing snapshot. The tests compare outcomes with the committed run, ignore differences in timing and check that a deliberately fabricated HTTP 200 fails scoring.

The first 44 cases call the [executor](../app/core/executor.py) directly. The final six run the [orchestrator](../app/core/orchestrator.py) with scripted classification and plan responses. For approval, the runner invokes the [route handler](../app/api/routes_workflows.py) and feeds the intercepted task arguments back into the worker's orchestration function. Redis uses an in-memory substitute. SQLAlchemy writes to in-memory SQLite. The optional safety, cache and judge stages are off.

The runner counts attempts at HTTPX's mock transport and checks the request body, destination, database receipts and backoff schedule. The saved run recorded 62 transport attempts, zero live model calls and zero inference charges. No external requests leave the process. Each timing covers fixture insertion, execution and checks in a single serial run. The p50 and p95 use nearest ranks. Actual backoff waits, human response time, a live message broker, model inference and network latency are excluded.

## Reproduce the timeout comparison

From a clone with the original revision available, run the probe first against the previous application code and then against this checkout.

```bash
old=$(mktemp -d)
git archive 3a35f4e5ade668e5b335488789103f9c5048032f app | tar -x -C "$old"
PYTHONPATH="$old" python benchmarks/timeout_probe.py
PYTHONPATH="$PWD" python benchmarks/timeout_probe.py
```

Only the single read-timeout probe was run on the original revision. No historical score for the full suite is available.

## Separate PostgreSQL concurrency test

[Two PostgreSQL sessions](../tests/test_postgres_delivery.py) raced to send the same notification while its response was delayed. One HTTP request reached the mock transport. The other session saw an outstanding reservation. After the response arrived, a later replay reused the stored receipt. This test uses a real temporary PostgreSQL cluster and no external notification service. It is separate from the 50 scenarios above.

Run on a non-root account with the repository dependencies installed.

```bash
python -m pip install pgserver==0.1.4
RUN_POSTGRES_TESTS=1 python -m pytest -q tests/test_postgres_delivery.py
```
