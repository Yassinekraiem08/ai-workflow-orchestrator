# Delivery under failure

Two questions drive these tests. When can a worker safely retry a request? What happens if another worker repeats the action before the first one knows the outcome?

| Experiment | Recorded result | What it checks |
| --- | --- | --- |
| [Fault matrix](matrix.json) | 200/200 cases matched, 302 mock HTTP attempts | Request data, retry limits, receipts, persisted step state and approval decisions |
| [PostgreSQL replay](replay.json) | 10,000/10,000 replays suppressed, 0 duplicate sends | Concurrent sessions attempting the same notification within a workflow run |

Both experiments use the [executor](../../app/core/executor.py) and [delivery code](../../app/tools/delivery.py). HTTPX intercepts outbound requests in memory. Neither experiment calls a model or a real notification provider. They measure execution behavior only. The [original 50 cases](../cases.json) remain a separate regression suite.

## Reproduce

Run from the repository root with Python 3.12 in a clean environment. No credentials are needed.

```bash
python -m pip install -r requirements.txt
python -m benchmarks.reliability.matrix
python -m pytest -q tests/test_reliability_matrix.py

# Optional local PostgreSQL experiment, tested as a non-root Linux user
python -m pip install pgserver==0.1.4
RUN_POSTGRES_TESTS=1 python -m pytest -q tests/test_postgres_delivery.py
python -m benchmarks.reliability.replay
```

Both benchmark commands exit nonzero on a failed check. Append `--save` to replace the corresponding JSON report. The [cluster helper](postgres.py) starts a temporary PostgreSQL server on a random loopback port, creates the ORM schema, and removes the cluster on exit. It ignores `DATABASE_URL`.

## Fault matrix

The [case generator](cases.py) combines six actions with 31 scenarios each. Webhooks use GET or POST. Slack sends a message. PagerDuty triggers, acknowledges or resolves an incident. Fourteen additional cases check provider-specific response bodies. The [runner](matrix.py) verifies a SHA-256 digest of the expanded fixtures and expectations before starting.

| Group | Matched | Coverage |
| --- | ---: | --- |
| Retry budgets | 48/48 | Limits below one and above five, final-attempt recovery and exhaustion. The harness checks requested delays of 1, 2, 4 and 8 seconds with a fake clock. |
| Uncertain delivery | 36/36 | A pre-send connection error followed by a read, write, protocol or proxy failure. The second failure must stop the retry loop. |
| HTTP responses | 30/30 | After a pool timeout, statuses 301, 408, 409, 429 and 502 must end the attempt without redirecting or retrying. |
| Input validation | 36/36 | Timeout bounds, destination overrides, unexpected fields, wrong types and invalid operations. No request may leave the tool. |
| Approval | 36/36 | 18 missing, wrong or unauthorized approvals blocked. 12 changes to reviewed arguments or destinations stopped execution. Six valid approvals recovered from a connection timeout. |
| Provider acknowledgements | 14/14 | Three valid and eleven malformed or negative Slack and PagerDuty responses, all with HTTP 2xx. |

Each case starts from a fresh run in SQLite. The 164 tool cases call the executor directly. The other 36 start from a saved plan and exercise the review gate, approval handler and database state. For accepted approvals, the dispatcher hands the job ID to an in-process worker, then the harness verifies the worker ignores the same job ID on replay. Redis and broker publication use test substitutes. The [negative control](../../tests/test_reliability_matrix.py) verifies that a fabricated HTTP 200 fails a timeout case.

These are deterministic scenarios, with shared code paths and related inputs. A passing case can mean rejecting a request or preserving an unknown outcome. The pass rate cannot estimate incident resolution, model accuracy or provider uptime.

## PostgreSQL replay

The [stress test](replay.py) starts after authorization at the executor's delivery boundary. It verifies 20 distinct PostgreSQL connections during warmup, then processes 100 keys sequentially. Twenty keys exercise each POST action. Each original dispatch pauses inside the mock transport after the database reservation commits. A different step in the same run repeats that action in 20 concurrent sessions. After releasing the original, four more bursts of 20 repeat it with fresh sessions.

| Original result | Originals | In-flight replays | Settled replays | Additional HTTP requests |
| --- | ---: | ---: | ---: | ---: |
| Accepted | 50 | 1,000 | 4,000 | 0 |
| HTTP 503 | 25 | 500 | 2,000 | 0 |
| Lost acknowledgement (read timeout) | 25 | 500 | 2,000 | 0 |
| **Total** | **100** | **2,000** | **8,000** | **0** |

The harness counted **100 mock requests and 100 persisted receipts** for 100 originals. Every in-flight replay needed a duplicate flag and an unknown outcome. Every settled replay needed a duplicate flag, the original outcome and the matching success flag. The [separate two-session test](../../tests/test_postgres_delivery.py) also races two initial reservations.

The protection applies to the same run, tool, destination and normalized arguments while the reservation exists. Changing the step ID or timeout preserves the key. A new run, destination or payload can send again. An unknown outcome requires reconciliation with the receiver. This test gives no guarantee of exactly-once delivery at a remote service.

The saved PostgreSQL 16.2 run took 26.472 seconds after warmup, including fixture creation and checks. It used one local Python process and concurrent database sessions. Elapsed time depends on the machine and excludes model inference, live network calls and broker latency.
