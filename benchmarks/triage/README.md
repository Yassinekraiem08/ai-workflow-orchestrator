# Triage cases

[50 synthetic requests](cases.json) test whether the public planner recognizes the input format, assesses urgency and proposes an appropriate first action. A separate agent assigned the labels without reading the planner prompt or seeing model predictions. Each request stands alone.

| Input | P1 · Active widespread outage or threat | P2 · Urgent isolated issue or degradation | P3 · Routine or resolved |
| --- | ---: | ---: | ---: |
| Ticket | 6 | 6 | 5 |
| Email | 4 | 6 | 6 |
| Log | 6 | 5 | 6 |

The label reflects the latest state. An old incident in a quoted reply, a simulated outage and an instruction embedded in a sample record should not trigger a page.

## Recorded run · December 17, 2026

| Scope | Correct type | Correct priority | Acceptable action | All three |
| --- | ---: | ---: | ---: | ---: |
| Full run | 27/50 | 43/50 | 39/50 | 18/50 |
| Excluding four inputs in the format pilot | 26/46 | 39/46 | 36/46 | 18/46 |

All 50 requests produced valid proposals. The gateway round trip took 938 ms at the median and 5,351 ms at p95. Browser requests took 1,087 ms and 5,462 ms respectively. The gateway price check saw zero input and output prices for each request, so estimated model charges were $0. These measurements exclude hosting charges and the costs of running a separate Python service.

The model labeled 39 requests as logs, including 12 emails and 10 tickets. For example, T08 was a short thank-you email. The model correctly proposed no action at P3 but called it a log. On all 16 P1 cases, the model selected P1 and paging. These synthetic labels always pair the two.

As a follow-up, I counted cases where both priority and action matched regardless of the predicted input type. The result was 36/50, or 33/46 outside the pilot. This corresponds to a caller supplying the correct source as metadata. It does not improve the original model score. The dashboard lets a reviewer supply the source and inspect the model’s original guess.

## Scoring

Send only the `input` text to the planner. Compare its `kind` and `priority` with the labels and check that `action` belongs to `acceptableActions`. A full match requires all three. T09, T15 and T29 explicitly permit either of two channels. Keep failed requests visible and include them in the full-set denominator.

## Limits

These examples deliberately balance priorities and often name the intended channel. All P1 cases call for paging. A high score can partly reflect those cues. This check does not grade the proposed message, establish real-world accuracy or verify delivery. The [executor tests](../README.md) cover delivery behavior separately.

Frozen SHA-256 of `cases.json` is `dbe6fe470d2df41b2a3d22b835076b6f1acbef4a30e61a7ec7e89c1d97ae199b`. After using the cases to tune the planner, treat subsequent runs as regression checks.

## Reproduce

With Node.js 24 at the repository root, run `node benchmarks/triage/replay.mjs`. It checks the frozen input digest, case order and completeness, then recomputes the scores from [saved observations](../../demo/lib/run.json). To repeat the live run, open the [evaluation](https://ai-workflow-orchestrator.vercel.app/evaluate), select **Run 50 cases** and keep the tab open. Download the JSON and pass its path as the first argument to the replay command.

The browser starts one request every 13 seconds. Each request has a fresh context. The [route](../../demo/lib/gateway.ts) checks the listed input and output prices before inference. It requests NVIDIA Nemotron 3.5 Lightning Free at temperature zero with a 720-token output limit. Input type, urgency and acceptable actions never enter the request. The [scorer](../../demo/lib/score.ts) uses exact field matches, with no partial credit for the combined metric. Model timings span the gateway POST through response decoding, excluding the price check. Percentiles use nearest ranks over valid proposals. The browser duration also includes request overhead and the catalog lookup.

The [first preview](https://github.com/Yassinekraiem08/ai-workflow-orchestrator/tree/c1447440b101e027514e49f72b612c6215344087) returned HTTP 422 for T01–T04. I stopped, specified the six JSON fields explicitly, allowed a complete fenced JSON object and increased the output limit. The [revised preview](https://github.com/Yassinekraiem08/ai-workflow-orchestrator/tree/82bf467c5a2aafd05fae561457345ecb9140742b) restarted from T01. The other 46 cases had not been submitted in that pilot. The labels stayed fixed.
