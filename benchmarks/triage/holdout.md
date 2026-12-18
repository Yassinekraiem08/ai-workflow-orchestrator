# Triage holdout

[250 synthetic requests](holdout.json) test how the planner handles new wording, conflicting signals and different reporting formats. A separate agent wrote and labeled the requests before evaluation without inspecting the updated router, planner prompt or predictions. The author knew the task definition and had written the [original 50 cases](cases.json).

| Source | P1 | P2 | P3 | Total |
| --- | ---: | ---: | ---: | ---: |
| Ticket | 28 | 28 | 28 | 84 |
| Email | 27 | 28 | 28 | 83 |
| Log | 28 | 27 | 28 | 83 |
| Total | 83 | 83 | 84 | 250 |

## Labels

Use the latest reported condition. P1 covers an active widespread outage or serious threat. P2 covers degraded service or a time-sensitive local problem. P3 covers routine work, exercises and resolved incidents. A routine request can still require a draft or scheduled notification.

Send only `input` to the planner. A full match requires both exact labels (`kind` and `priority`) and one action in `acceptableActions`. Nineteen cases allow two channels, including four that accept either a page or an emergency webhook. Another 39 require no action. Report failed requests separately and keep them in the full-set denominator.

## Scope and reuse

All 250 inputs are distinct from one another and the original 50. Before freezing, the author checked pairs for similar wording using sets of lowercased words matching `[a-z]{2,}`. The highest Jaccard similarity involving a new case was 0.308. Different wording can still describe similar incidents.

The mix is deliberately balanced. Many requests identify a delivery channel, all P1 cases accept paging, and each email includes a subject line. The labels reflect one author's judgments. Scores measure routing on this set and say little about message quality, real traffic frequencies or successful delivery. Once the results inform changes, use this set for regression tests and reserve fresh requests for a new evaluation.

Frozen SHA-256 of `holdout.json` is `1b40236867d712c0190e833c0e6d7e5f071e9c1ef291c7502842f7fa34442792`.

## Secondary check with a shared context

After a connection interruption during the individual evaluation, I also ran one [separate classification request](https://github.com/Yassinekraiem08/ai-workflow-orchestrator/blob/4c8c53f48388e6a4743e55be252cc48a9154bbfd/demo/app/api/holdout/route.ts). The same model received all 250 ID and text pairs in order. It returned a CSV row per incident in 24.708 seconds for the whole batch. No reference labels were included.

| Classifier | Source | Priority | Action | All three |
| --- | ---: | ---: | ---: | ---: |
| Batch model | 137/250 | 184/250 | 183/250 | 83/250 |
| Batch model with frozen rules | 218/250 | 206/250 | 209/250 | 175/250 |

The model shared context across reports and returned labels only. The interactive planner uses a fresh context and generates a title, reason and draft as well. Keep these results separate from the single-report scores. The two runs reuse the same 250 reports. The batch adds no new test cases.

Run `node benchmarks/triage/batch.mjs` to score the [exact prompt and raw output](batch.json). The preview handler checks zero listed input and output prices before inference. The production deployment omits this handler.
