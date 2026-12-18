# Triage cases

[50 synthetic requests](cases.json) test whether the public planner recognizes the input format, assesses urgency and proposes an appropriate first action. A separate agent assigned the labels without reading the planner prompt or seeing model predictions. Each request stands alone.

| Input | P1 · Active widespread outage or threat | P2 · Urgent isolated issue or degradation | P3 · Routine or resolved |
| --- | ---: | ---: | ---: |
| Ticket | 6 | 6 | 5 |
| Email | 4 | 6 | 6 |
| Log | 6 | 5 | 6 |

The label reflects the latest state. An old incident in a quoted reply, a simulated outage and an instruction embedded in a sample record should not trigger a page.

## Scoring

Send only the `input` text to the planner. Compare its `kind` and `priority` with the labels and check that `action` belongs to `acceptableActions`. A full match requires all three. T09, T15 and T29 explicitly permit either of two channels. Keep failed requests visible and include them in the full-set denominator.

## Limits

These examples deliberately balance priorities and often name the intended channel. All P1 cases call for paging. A high score can partly reflect those cues. This check does not grade the proposed message, establish real-world accuracy or verify delivery. The [executor tests](../README.md) cover delivery behavior separately.

Frozen SHA-256 of `cases.json` is `dbe6fe470d2df41b2a3d22b835076b6f1acbef4a30e61a7ec7e89c1d97ae199b`. After using the cases to tune the planner, treat subsequent runs as regression checks.
