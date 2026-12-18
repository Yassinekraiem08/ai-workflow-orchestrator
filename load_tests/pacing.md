# Paced arrivals

Use the [queue benchmark setup](README.md#reproduce), then run the same harness with a target arrival rate.

```bash
python load_tests/scale.py --jobs 1000 --clients 100 --workers 16 --rate 50 --output /tmp/paced.json
```

At 50 jobs per second, job zero is due at the barrier and each subsequent job is due 20 ms later. The 100 persistent clients share one schedule. A client can have one submission in flight. When all are busy, overdue jobs keep their original deadlines and start as clients become free. Omit `--rate` for the original saturation test.

## Which latency matters?

Suppose a client becomes free 50 ms after a job was due. If the response then takes 1 ms, `summary.api` records 1 ms while `summary.pacing.scheduled_to_response` records 51 ms. Counting only the first value hides the backlog at the load generator.

- **Arrival timing.** `start_lag` measures the delay from each scheduled slot to the actual POST start. `peak_waiting` counts the largest number of other due jobs still waiting immediately after a submission starts. `summary.peak_in_flight` counts active calls.
- **Latency.** `scheduled_to_response` includes every attempt, including errors and timeouts. `scheduled_to_result` uses only IDs with a completed database result. Read it with the missing, duplicate and error counts. All three distributions use nearest-rank percentiles in milliseconds.
- **Rate.** The target applies to the whole client pool. The first slot is due immediately, so `observed_starts_per_s` divides the number of intervals (jobs minus one) by time from the barrier to the final start. `observed_responses_per_s` divides all returned attempts by time to the final response. `summary.completed_per_s` includes queue drain.

Each trace sample adds cumulative starts and the interval's p95 from scheduled arrival to response. The scheduler uses absolute monotonic deadlines. The reporting timestamps share the host clock with the worker and database. For a rate sweep, keep the job count, worker slots, client pool and hardware fixed and save one file per rate. If the launch rate falls behind or start lag grows, report both alongside API latency.
