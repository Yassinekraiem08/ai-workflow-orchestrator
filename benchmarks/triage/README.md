# Incident triage

[Dashboard](https://ai-workflow-orchestrator.vercel.app/#triage) · [Individual observations](../../demo/lib/observations.json) · [250 held-out reports](holdout.json) · [Labeling decisions](holdout.md)

The application uses an existing model. There is no training step. The 50 development reports informed the routing rules. A separate author prepared 250 new synthetic reports without seeing the updated router or the model predictions. These are 300 distinct inputs in two sets with different purposes.

## Individual evaluation on 250 new reports

The [router and rubric](https://github.com/Yassinekraiem08/ai-workflow-orchestrator/tree/b8e95b42d84e5dc6d2e2c58f8a3f2760d23a9e62) were frozen before submitting the holdout. Each input went to the [planner](../../demo/lib/gateway.ts) in a separate request. Neither the model nor the [routing rules](../../demo/lib/router.ts) received a reference label. A full match requires the correct source, priority and an allowed action. The score ignores message wording, title accuracy and subsequent delivery.

- **Model only** grades the three labels from the model's six-field JSON response.
- **Rules only** grades local pattern matching with no inference. This option remains available when the gateway is busy.
- **Assisted** grades the same model reply after applying the frozen rules. Strong evidence selects the rule proposal. Otherwise a recognized envelope can correct the source while the model supplies priority and action. Missing or invalid replies are misses for both model-based methods.

| Method | Source | Priority | Action | All three |
| --- | ---: | ---: | ---: | ---: |
| Model only | 120/250 | 191/250 | 176/250 | 81/250 (32.4%) |
| Rules only | 245/250 | 177/250 | 191/250 | 167/250 (66.8%) |
| Assisted | 225/250 | 207/250 | 205/250 (82.0%) | 179/250 (71.6%) |

The rules found strong signals on 127 inputs. The assisted policy still required a valid model reply. Compared with the raw replies, assistance turned 103 misses into full matches and five matches into misses. The combined policy missed both targets of 90% acceptable actions and 85% full matches. On the 213 reports outside the pacing pilot, it matched all three fields on 150 (70.4%).

**A regression worth seeing.** The model identified 74 of 83 P1 incidents. The assisted policy identified 71. The rules downgraded H126, H199 and H236 to P2. H126 described exposed payment records across merchants. The [review screen](../../demo/app/page.tsx) now highlights P1 disagreements and preserves both decisions. These scores give no credit for a human correcting an error.

There were 248 valid replies. H001 and H151 returned HTTP 429 and stayed in the denominator. The median gateway time was 841 ms and p95 was 1,737 ms across valid replies. These durations exclude the price lookup, browser overhead and deliberate waiting between calls.

A [pacing pilot](pacing-pilot.json) attempted the first 37 incidents at 3.2-second intervals. The gateway returned 12 valid plans and 25 rate limits. I stopped and [restarted at the usual cadence](https://github.com/Yassinekraiem08/ai-workflow-orchestrator/tree/8190e860fa2c738dd7daceac4adabb2a71b0c949), with at least 13 seconds between starts and a minute after a rate limit. I kept the labels, model, prompt, routing policy and scoring fixed. No pilot prediction replaced a failed response in the final run.

The [single-batch check](holdout.md#secondary-check-with-a-shared-context) reused these reports in a shared context with a different response format. Its latency and accuracy stay separate from the main test. All reports are synthetic. The labels come from one author, with many explicit source and channel cues. These results cannot predict production accuracy.

### Reproduce the 250-case evaluation

With Node.js 24, run `node benchmarks/triage/compare.mjs` at the repository root to check the frozen dataset digest and rescore the saved observations offline. To repeat the live test, select **Holdout · 250** on the [evaluation page](https://ai-workflow-orchestrator.vercel.app/evaluate). Leave the tab open until the count reaches 250, download the JSON and pass its path to the same command. The browser stores synthetic outcomes in tab storage so a refresh can resume at the next case. Rate limits, output formatting and model availability can change.

## Development set

[50 synthetic requests](cases.json) test whether the public planner recognizes the input format, assesses urgency and proposes an appropriate first action. A separate agent assigned the labels without reading the planner prompt or seeing model predictions. Each request stands alone.

| Input | P1 · Active widespread outage or threat | P2 · Urgent isolated issue or degradation | P3 · Routine or resolved |
| --- | ---: | ---: | ---: |
| Ticket | 6 | 6 | 5 |
| Email | 4 | 6 | 6 |
| Log | 6 | 5 | 6 |

The label reflects the latest state. An old incident in a quoted reply, a simulated outage and an instruction embedded in a sample record should not trigger a page.

### Original model run · December 17, 2026

| Scope | Correct type | Correct priority | Acceptable action | All three |
| --- | ---: | ---: | ---: | ---: |
| Full run | 27/50 | 43/50 | 39/50 | 18/50 |
| Excluding four inputs in the format pilot | 26/46 | 39/46 | 36/46 | 18/46 |

All 50 requests produced valid proposals. The gateway round trip took 938 ms at the median and 5,351 ms at p95. Browser requests took 1,087 ms and 5,462 ms respectively. The gateway price check saw zero input and output prices for each request, so estimated model charges were $0. These measurements exclude hosting charges and the costs of running a separate Python service.

The model labeled 39 requests as logs, including 12 emails and 10 tickets. For example, T08 was a short thank-you email. The model correctly proposed no action at P3 but called it a log. On all 16 P1 cases, the model selected P1 and paging. These synthetic labels always pair the two.

As a follow-up, I counted cases where both priority and action matched regardless of the predicted input type. The result was 36/50, or 33/46 outside the pilot. This corresponds to a caller supplying the correct source as metadata. It does not improve the original model score. The sandbox lets the reviewer supply the source and inspect the model’s original guess.

### Scoring

Send only the `input` text to the planner. Compare its `kind` and `priority` with the labels and check that `action` belongs to `acceptableActions`. A full match requires all three. T09, T15 and T29 explicitly permit either of two channels. Keep failed requests visible and include them in the full-set denominator.

### Limits

These examples deliberately balance priorities and often name the intended channel. All P1 cases call for paging. A high score can partly reflect those cues. This check does not grade the proposed message, establish real-world accuracy or verify delivery. The [executor tests](../README.md) cover delivery behavior separately.

Frozen SHA-256 of `cases.json` is `dbe6fe470d2df41b2a3d22b835076b6f1acbef4a30e61a7ec7e89c1d97ae199b`. After using the cases to tune the planner, treat subsequent runs as regression checks.

### Reproduce the original 50

With Node.js 24 at the repository root, run `node benchmarks/triage/replay.mjs`. It checks the frozen input digest, case order and completeness, then recomputes the scores from [saved observations](../../demo/lib/run.json). To repeat the live run, open the [evaluation](https://ai-workflow-orchestrator.vercel.app/evaluate), select **Run 50 cases** and keep the tab open. Download the JSON and pass its path as the first argument to the replay command.

The browser starts one request every 13 seconds. Each request has a fresh context. The [route](../../demo/lib/gateway.ts) checks the listed input and output prices before inference. It requests NVIDIA Nemotron 3.5 Lightning Free at temperature zero with a 720-token output limit. Input type, urgency and acceptable actions never enter the request. The [scorer](../../demo/lib/score.ts) uses exact field matches, with no partial credit for the combined metric. Model timings span the gateway POST through response decoding, excluding the price check. Percentiles use nearest ranks over valid proposals. The browser duration also includes request overhead and the catalog lookup.

The [first preview](https://github.com/Yassinekraiem08/ai-workflow-orchestrator/tree/c1447440b101e027514e49f72b612c6215344087) returned HTTP 422 for T01–T04. I stopped, specified the six JSON fields explicitly, allowed a complete fenced JSON object and increased the output limit. The [revised preview](https://github.com/Yassinekraiem08/ai-workflow-orchestrator/tree/82bf467c5a2aafd05fae561457345ecb9140742b) restarted from T01. The other 46 cases had not been submitted in that pilot. The labels stayed fixed.
