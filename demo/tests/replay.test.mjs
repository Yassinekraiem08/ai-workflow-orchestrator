import assert from "node:assert/strict";
import { test } from "node:test";
import { receipt, faults, scenarios } from "../lib/scenarios.ts";

test("every external simulation refers to a measured scenario with the right tool", () => {
  for (const { action } of scenarios) {
    if (action === "email_draft") continue;
    for (const fault of Object.keys(faults)) {
      const row = receipt(action, fault);
      assert.equal(row.tool, action);
      assert.ok(row.passed);
      assert.equal(
        row.outcome,
        { recovery: "accepted", exhausted: "not_sent" }[fault] ?? fault,
      );
      if (fault === "recovery") assert.ok(row.attempts > 1);
      if (fault === "unknown") assert.equal(row.attempts, 1);
    }
  }
  assert.equal(receipt("none", "unknown"), null);
  assert.equal(receipt("email_draft", "accepted"), null);
});
