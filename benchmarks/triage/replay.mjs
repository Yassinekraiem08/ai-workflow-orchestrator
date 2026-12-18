import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { grade, summarize } from "../../demo/lib/score.ts";

const src = readFileSync(new URL("cases.json", import.meta.url));
assert.equal(
  createHash("sha256").update(src).digest("hex"),
  "dbe6fe470d2df41b2a3d22b835076b6f1acbef4a30e61a7ec7e89c1d97ae199b",
);
const suite = JSON.parse(src);
const saved =
  process.argv[2] || new URL("../../demo/lib/run.json", import.meta.url);
const rows = JSON.parse(readFileSync(saved));
assert.deepEqual(
  rows.map((r) => r.id),
  suite.map((q) => q.id),
  "Expected one observation per input in frozen order",
);
for (const row of rows) {
  assert.ok(
    Number.isInteger(row.status) &&
      Number.isFinite(row.durationMs) &&
      row.durationMs >= 0,
  );
  if (row.status === 200) {
    assert.ok(
      row.plan &&
        row.plan.model &&
        row.plan.action &&
        row.plan.kind &&
        row.plan.priority,
    );
    assert.ok(Number.isFinite(row.plan.latencyMs) && row.plan.latencyMs >= 0);
  } else assert.equal(row.plan, undefined);
}
const pairs = suite.map((q, i) => grade(q, rows[i]));
const joint = (xs) => xs.filter((r) => r.action && r.priority).length;
console.log(
  "Priority and action",
  joint(pairs),
  "of 50,",
  joint(pairs.slice(4)),
  "of 46 outside the pilot",
);
console.table({
  full: summarize(suite, rows),
  "without pilot": summarize(suite.slice(4), rows.slice(4)),
});
for (const key of ["ticket", "email", "log"]) {
  const cases = suite.filter((q) => q.kind === key);
  console.log(
    key,
    summarize(
      cases,
      rows.filter((r) => cases.some((q) => q.id === r.id)),
    ),
  );
}
console.log(
  "Misses",
  rows
    .filter((row, i) => !grade(suite[i], row).correct)
    .map((r) => r.id)
    .join(", "),
);
