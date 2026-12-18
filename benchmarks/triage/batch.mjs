// Secondary classification experiment. The main scoring script evaluates
// individual requests and retains every failed response in the denominator.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createHash } from "node:crypto";
import { grade } from "../../demo/lib/score.ts";
import { routeIncident, combine } from "../../demo/lib/router.ts";
const read = (name) => readFileSync(new URL(name, import.meta.url));
const batch = JSON.parse(read("batch.json"));
assert.equal(batch.status, 200);
assert.equal(batch.finish, "stop");
const text = read("holdout.json");
assert.equal(
  createHash("sha256").update(text).digest("hex"),
  "1b40236867d712c0190e833c0e6d7e5f071e9c1ef291c7502842f7fa34442792",
);
const cases = JSON.parse(text);
const lines = batch.output.trim().split(/\r?\n/);
assert.equal(lines.length, cases.length);
function report(assisted) {
  const scores = cases.map((q, i) => {
    const [id, kind, priority, action, ...extra] = lines[i].split(",");
    assert.equal(id, q.id);
    assert.equal(extra.length, 0);
    const raw = { kind, priority, action };
    const plan = assisted ? combine(routeIncident(q.input), raw) : raw;
    return grade(q, { id, status: 200, plan });
  });
  return Object.fromEntries(
    ["kind", "priority", "action", "correct"].map((k) => [
      k,
      scores.filter((s) => s[k]).length,
    ]),
  );
}
console.log(
  JSON.stringify(
    {
      reports: cases.length,
      batchMs: batch.batchMs,
      model: report(false),
      assisted: report(true),
    },
    null,
    2,
  ),
);
