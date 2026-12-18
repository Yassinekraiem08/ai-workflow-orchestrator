import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createHash } from "node:crypto";
import { summarize, grade } from "../../demo/lib/score.ts";
import { combine, routeIncident } from "../../demo/lib/router.ts";

const file = (name) => readFileSync(new URL(name, import.meta.url));
const cases = file("holdout.json");
assert.equal(
  createHash("sha256").update(cases).digest("hex"),
  "1b40236867d712c0190e833c0e6d7e5f071e9c1ef291c7502842f7fa34442792",
);
assert.deepEqual(cases, file("../../demo/lib/holdout.json"));
const suite = JSON.parse(cases);
assert.equal(suite.length, 250);
assert.equal(new Set(suite.map((x) => x.input.trim())).size, suite.length);
const rows = JSON.parse(
  process.argv[2]
    ? readFileSync(process.argv[2])
    : file("../../demo/lib/observations.json"),
);
assert.deepEqual(
  rows.map((r) => r.id),
  suite.map((q) => q.id),
  "Expected one request per input, in order",
);
const rules = [],
  hybrid = [];
let confident = 0,
  fixed = 0,
  lost = 0;
for (const [i, row] of rows.entries()) {
  const q = suite[i];
  assert.ok(
    Number.isInteger(row.status) &&
      Number.isFinite(row.durationMs) &&
      row.durationMs >= 0,
  );
  if (row.status === 200) {
    assert.ok(
      row.plan?.model && row.plan.action && row.plan.kind && row.plan.priority,
    );
    assert.ok(Number.isFinite(row.plan.latencyMs) && row.plan.latencyMs >= 0);
  } else assert.equal(row.plan, undefined);
  const decision = routeIncident(q.input);
  confident += Number(decision.confident);
  rules.push({ id: q.id, status: 200, plan: decision.proposal });
  const result = row.plan ? { ...row, plan: combine(decision, row.plan) } : row;
  hybrid.push(result);
  const before = grade(q, row).correct,
    after = grade(q, result).correct;
  fixed += Number(!before && after);
  lost += Number(before && !after);
}
const { total, source, priority, action, all } = summarize(suite, rules);
const critical = suite.flatMap((q, i) => (q.priority === "P1" ? [i] : []));
const p1 = (data) =>
  critical.filter((i) => data[i].plan?.priority === "P1").length;
const downgrades = critical
  .filter(
    (i) => rows[i].plan?.priority === "P1" && hybrid[i].plan?.priority !== "P1",
  )
  .map((i) => suite[i].id);

console.log(
  JSON.stringify(
    {
      model: summarize(suite, rows),
      rules: { total, source, priority, action, all },
      hybrid: summarize(suite, hybrid),
      confident,
      fixed,
      lost,
      critical: {
        total: critical.length,
        model: p1(rows),
        hybrid: p1(hybrid),
        downgrades,
      },
      afterPacingPilot: summarize(suite.slice(37), hybrid.slice(37)),
      failed: rows
        .filter((r) => !r.plan)
        .map((r) => ({ id: r.id, status: r.status })),
    },
    null,
    2,
  ),
);
