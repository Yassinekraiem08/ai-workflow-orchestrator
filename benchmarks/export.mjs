// Vercel builds from demo/. Publish a small, reproducible view of the original runs.
import { readFileSync, writeFileSync } from "node:fs";
import assert from "node:assert/strict";

const read = (name) => JSON.parse(readFileSync(new URL(name, import.meta.url)));
const load = (name) => read("../load_tests/results/" + name + ".json");
const comparisons = [1, 4, 16].map((workers) => {
  const before = load("direct-" + workers),
    after = load("outbox-" + workers);
  for (const r of [before, after]) {
    assert.equal(r.setup.clients, 100);
    assert.equal(r.setup.jobs, 1000);
    assert.equal(r.setup.workers, workers);
    assert.equal(r.summary.passed, true);
  }
  return {
    workers,
    direct: before.summary.completed_per_s,
    outbox: after.summary.completed_per_s,
  };
});
const first = load("outbox-100k");
const scale = load("two-inserts-100k");
for (const run of [first, scale]) {
  assert.equal(run.setup.jobs, 100000);
  assert.equal(run.setup.clients, 100);
  assert.equal(run.setup.workers, 16);
  assert.equal(run.summary.passed, true);
}
const paced = [50, 100, 200, 300].map((rate) => {
  const { setup, summary } = load("paced-" + rate);
  assert.equal(setup.rate, rate);
  assert.equal(setup.jobs, 180 * rate);
  assert.equal(setup.clients, 100);
  assert.equal(setup.workers, 16);
  assert.equal(setup.source_sha256, scale.setup.source_sha256);
  assert.equal(summary.passed, true);
  return {
    rate,
    jobs: setup.jobs,
    active: summary.peak_in_flight,
    throughput: summary.completed_per_s,
    api: summary.api.p95_ms,
    reply: summary.pacing.scheduled_to_response.p95_ms,
    result: summary.pacing.scheduled_to_result.p95_ms,
  };
});
const snapshot = {
  paced,
  ...scale,
  first,
  comparisons,
  matrix: read("reliability/matrix.json"),
  replay: read("reliability/replay.json").summary,
  crash: read("crash/results.json").checks,
};
const output = new URL("../demo/lib/scale.json", import.meta.url);
if (process.argv.includes("--check")) assert.deepEqual(read(output), snapshot);
else writeFileSync(output, JSON.stringify(snapshot, null, 0) + "\n");
