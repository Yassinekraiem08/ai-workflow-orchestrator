import { test } from "node:test";
import assert from "node:assert/strict";
import { readCheckpoint } from "../lib/checkpoint.ts";
const dev = [{ id: "D1" }],
  holdout = [{ id: "H1" }, { id: "H2" }];
const saved = {
  blind: true,
  nextAt: 100000,
  rows: [
    {
      id: "H1",
      status: 200,
      durationMs: 932,
      plan: {
        model: "example",
        kind: "ticket",
        priority: "P2",
        action: "none",
        latencyMs: 778,
      },
    },
    { id: "H2", status: 429, durationMs: 129 },
  ],
};
const decode = (obj) => readCheckpoint(JSON.stringify(obj), dev, holdout);
test("refresh retains valid plans and failures without skipping a case", () => {
  assert.deepEqual(decode(saved), saved);
  assert.deepEqual(decode({ ...saved, rows: saved.rows.slice(0, 1) }).rows, [
    saved.rows[0],
  ]);
});
test("a mismatched suite or shuffled IDs cannot restore stale progress", () => {
  assert.equal(decode({ ...saved, blind: false }), null);
  assert.equal(decode({ ...saved, rows: saved.rows.toReversed() }), null);
});
test("a broken checkpoint does not prevent starting another evaluation", () => {
  assert.equal(readCheckpoint("{", dev, holdout), null);
  assert.equal(
    decode({ ...saved, rows: [{ ...saved.rows[0], plan: null }] }),
    null,
  );
  assert.equal(
    decode({ ...saved, rows: [{ ...saved.rows[0], status: 429 }] }),
    null,
  );
});
