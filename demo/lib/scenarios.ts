import type { Proposal } from "./gateway";
import execution from "./execution.json" with { type: "json" };

export const repo =
  "https://github.com/Yassinekraiem08/ai-workflow-orchestrator";
export type Action = Proposal["action"];
export type Scenario = Omit<Proposal, "model" | "latencyMs"> & {
  input: string;
  model?: string;
  latencyMs?: number;
};
export const scenarios: Scenario[] = [
  {
    title: "Checkout outage",
    kind: "ticket",
    priority: "P1",
    action: "pagerduty_incident",
    input:
      "INC-9841  ·  Payments\n\nCheckout has returned HTTP 503 for every EU order since 02:12 UTC. The gateway reports connection failures to fraud-check. US orders still work.",
    reason:
      "All EU checkouts are failing. The fraud service is a lead, but the root cause is unconfirmed.",
    message:
      "Page Payments on-call. EU checkout is returning HTTP 503 on every request. Check the fraud service connection and confirm regional impact.",
  },
  {
    title: "Database saturation",
    kind: "log",
    priority: "P2",
    action: "slack_notification",
    input:
      "03:00:02 ERROR worker-03 DB pool exhausted\n03:00:05 WARN report.generate retrying\n03:00:09 ERROR worker-04 connection timeout\n03:00:13 INFO interactive queries healthy",
    reason:
      "Two report workers are timing out. Interactive queries are still healthy, so the impact appears limited to reporting.",
    message:
      "Ask the database team to check pool utilization for the reporting workers. Workers 03 and 04 timed out. Interactive queries still look healthy.",
  },
  {
    title: "Inventory sync",
    kind: "ticket",
    priority: "P2",
    action: "webhook",
    input:
      "OPS-214  ·  Inventory\n\nInventory sync failed on the London warehouse feed. Open a reconciliation request via the inventory webhook. Other locations are up to date.",
    reason:
      "The incident affects one warehouse. The request explicitly calls for a reconciliation job.",
    message:
      "Request inventory reconciliation for the London warehouse feed. Check existing jobs before scheduling a new one.",
  },
  {
    title: "Duplicate charge",
    kind: "email",
    priority: "P2",
    action: "email_draft",
    input:
      "Subject: Charged twice for the same order\n\nI see two charges of $149.99 for order 28847. Can you check what happened before my bank statement closes tomorrow?",
    reason:
      "The customer reports a possible duplicate payment. A transaction check is needed before promising a refund.",
    message:
      "Thanks for flagging the second charge on order 28847. Could you confirm whether both charges have posted or one still shows as pending? Please leave out any card details.",
  },
];
export const labels = {
  pagerduty_incident: "Page on-call",
  slack_notification: "Notify Slack",
  webhook: "Call webhook",
  email_draft: "Prepare draft",
  none: "Hold for review",
};
export const faults = {
  recovery: "Connection failure, then recovery",
  accepted: "Healthy connection",
  unknown: "Response lost",
  rejected: "Request denied",
  exhausted: "Connection stays down",
};
export type Fault = keyof typeof faults;

const cases = {
  pagerduty_incident: {
    recovery: "page-connect-recovery",
    accepted: "page-enqueued",
    unknown: "page-receipt-lost",
    rejected: "page-bad-request",
    exhausted: "page-retry-limit",
  },
  slack_notification: {
    recovery: "slack-connect-recovery",
    accepted: "slack-text-ok",
    unknown: "slack-read-failed",
    rejected: "slack-forbidden",
    exhausted: "slack-retry-limit",
  },
  webhook: {
    recovery: "hook-connect-recovery",
    accepted: "hook-created",
    unknown: "hook-receipt-lost",
    rejected: "hook-server-error",
    exhausted: "hook-retry-limit",
  },
};

// Replay only measured executor outcomes. The scenario text never goes to a destination.
export function receipt(action: Action, fault: Fault) {
  if (action === "email_draft" || action === "none") return null;
  const id = cases[action][fault];
  const result = execution.cases.find(
    (row) => row.id === id && row.tool === action,
  );
  if (!result) throw new Error("Missing executor case " + id);
  return result;
}
