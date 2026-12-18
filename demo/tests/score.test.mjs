import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { grade, summarize } from "../lib/score.ts";

const read = (path) => JSON.parse(readFileSync(new URL(path, import.meta.url)));
const questions = read("../lib/triage.json");
const execution = read("../lib/execution.json");

test("browser reports match the frozen labels and Python executor results", () => {
  assert.equal(questions.length, 50);
  assert.equal(new Set(questions.map((q) => q.id)).size, 50);
  if (process.env.VERCEL) return;
  assert.deepEqual(questions, read("../../benchmarks/triage/cases.json"));
  assert.deepEqual(execution, read("../../benchmarks/results.json"));
});

test("match requires all fields and an accepted action, outages stay in denominator", () => {
  const q = {
    id: "1",
    kind: "ticket",
    priority: "P2",
    acceptableActions: ["slack_notification", "webhook"],
  };
  const r = {
    id: q.id,
    status: 200,
    plan: { kind: "ticket", priority: "P2", action: "webhook", latencyMs: 42 },
  };
  assert.equal(grade(q, r).correct, true);
  for (const edit of [
    { kind: "email" },
    { priority: "P1" },
    { action: "none" },
  ])
    assert.equal(
      grade(q, { ...r, plan: { ...r.plan, ...edit } }).correct,
      false,
    );
  assert.equal(grade(q, { ...r, status: 429 }).correct, false);
  const report = summarize(
    [q, { ...q, id: "2" }, { ...q, id: "3" }],
    [r, { id: "2", status: 503 }],
  );
  assert.deepEqual(report, {
    all: 1,
    total: 3,
    source: 1,
    priority: 1,
    action: 1,
    timed: 1,
    p50: 42,
    p95: 42,
  });
});
