import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { createHash } from "node:crypto";
import { grade, summarize } from "../lib/score.ts";
import { routeIncident, combine } from "../lib/router.ts";

const read = (name) =>
  readFileSync(new URL("../lib/" + name + ".json", import.meta.url));
const snapshot = JSON.parse(read("scale"));
const { setup, summary, samples, replay, matrix, crash } = snapshot;
const frozen = read("holdout"),
  cases = JSON.parse(frozen);
const seen = new Set(JSON.parse(read("triage")).map((x) => x.input.trim()));
const rows = JSON.parse(read("observations"));

test(
  "exported dashboard matches its original source files",
  { skip: !!process.env.VERCEL },
  () => {
    const script = fileURLToPath(
      new URL("../../benchmarks/export.mjs", import.meta.url),
    );
    execFileSync(process.execPath, [script, "--check"]);
  },
);
test("sampled queue and response counters reconcile with the summary", () => {
  const last = samples.at(-1);
  assert.equal(last.responses, setup.jobs);
  assert.equal(last.completed, summary.completed_accepted);
  assert.equal(
    last.queued + last.broker_depth + last.pending_outbox + last.unacked,
    0,
  );
  assert.equal(Math.max(...samples.map((s) => s.queued)), summary.peak_queued);
  assert.equal(
    Math.max(...samples.map((s) => s.broker_depth)),
    summary.peak_broker_depth,
  );
  for (let i = 1; i < samples.length; i++) {
    assert.ok(samples[i].s > samples[i - 1].s);
    assert.ok(samples[i].completed >= samples[i - 1].completed);
    assert.ok(samples[i].responses >= samples[i - 1].responses);
    if (samples[i].responses === samples[i - 1].responses)
      assert.equal(samples[i].api_p95_ms, null);
  }
});
test("throughput includes drain time and all accepted synthetic jobs reconcile", () => {
  assert.equal(summary.accepted_unique, setup.jobs);
  assert.equal(summary.executions, summary.completed_accepted);
  assert.equal(
    summary.duplicate_executions +
      summary.wrong_output +
      summary.missing_completions,
    0,
  );
  assert.ok(
    Math.abs(summary.total_s - summary.submit_s - summary.drain_s) < 0.002,
  );
  assert.ok(
    Math.abs(
      summary.completed_accepted / summary.total_s - summary.completed_per_s,
    ) < 0.01,
  );
  assert.ok(
    summary.api.p50_ms <= summary.api.p95_ms &&
      summary.api.p95_ms <= summary.api.p99_ms,
  );
});
test("replay attempts are separate from original sends and matrix checks", () => {
  assert.equal(
    replay.in_flight_replays + replay.settled_replays,
    replay.replays,
  );
  assert.equal(
    replay.in_flight_correct + replay.settled_correct,
    replay.correct_suppressions,
  );
  assert.equal(
    replay.originals + replay.duplicate_sends,
    replay.mock_http_requests,
  );
  const groups = Object.values(matrix.groups);
  for (const field of ["passed", "total", "mock_http_attempts"]) {
    assert.equal(
      groups.reduce((n, g) => n + g[field], 0),
      matrix.summary[field],
    );
  }
});
test("crash evidence distinguishes broker redelivery from duplicate side effects", () => {
  const after = crash.find((c) => c.cut === "after");
  assert.equal(after.observed_events.received, 2);
  assert.equal(after.observed_events.returned_ignored, 1);
  assert.equal(after.tool_records, 1);
  const receipt = crash.find((c) => c.cut === "receiver");
  assert.equal(receipt.observed_events.receiver, 1);
  assert.equal(receipt.automatic_recovery_status, "dead_letter");
  assert.equal(receipt.delivery, "unknown");
  assert.equal(receipt.retry_duplicate_suppressed, true);
});
test("the held-out reports are frozen and disjoint from development", () => {
  assert.equal(
    createHash("sha256").update(frozen).digest("hex"),
    "1b40236867d712c0190e833c0e6d7e5f071e9c1ef291c7502842f7fa34442792",
  );
  assert.equal(cases.length, 250);
  for (const q of cases) {
    assert.ok(q.input.trim() && q.input.length <= 1600);
    assert.ok(!seen.has(q.input.trim()));
    seen.add(q.input.trim());
  }
  assert.equal(seen.size, 300);
});
test("each held-out request has one ordered outcome with no pilot substitution", () => {
  assert.deepEqual(
    rows.map((r) => r.id),
    cases.map((q) => q.id),
  );
  assert.equal(new Set(rows.map((r) => r.id)).size, 250);
  for (const r of rows) {
    assert.ok(r.durationMs >= 0);
    assert.equal(!!r.plan, r.status === 200);
    if (r.plan)
      assert.equal(r.plan.model, "nvidia/nemotron-3.5-lightning-free");
  }
});
test("adding rules never imputes missing model observations or changes timings", () => {
  const assisted = rows.map((r, i) =>
    r.plan ? { ...r, plan: combine(routeIncident(cases[i].input), r.plan) } : r,
  );
  const report = summarize(cases, assisted);
  const raw = summarize(cases, rows);
  for (const field of ["p50", "p95", "total", "timed"])
    assert.equal(report[field], raw[field]);
  const failures = assisted.filter((r) => r.status !== 200);
  assert.equal(raw.timed + failures.length, cases.length);
  for (const row of failures)
    assert.equal(
      grade(
        cases.find((q) => q.id === row.id),
        row,
      ).correct,
      false,
    );
});

test("paced measurements retain scheduled arrivals and active concurrency", () => {
  assert.deepEqual(
    snapshot.paced.map((p) => p.rate),
    [50, 100, 200, 300],
  );
  for (const p of snapshot.paced) {
    assert.equal(p.jobs, 180 * p.rate);
    assert.ok(p.active >= 1 && p.active <= 100);
    assert.ok(p.reply >= p.api);
    assert.ok(p.throughput > 0 && p.result > 0);
  }
});
