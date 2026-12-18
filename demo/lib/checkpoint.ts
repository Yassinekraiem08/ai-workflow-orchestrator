import type { Observation, TriageCase } from "./score";

// Only the fixed evaluation's classifications are saved. This store never
// receives the visitor's incident text, prompts or a provider credential.
export type Checkpoint = {
  blind: boolean;
  rows: Observation[];
  nextAt: number;
};
export const checkpointKey = "triage-evaluation-v2";
export function readCheckpoint(
  raw: string | null,
  dev: TriageCase[],
  holdout: TriageCase[],
): Checkpoint | null {
  if (!raw) return null;
  try {
    const saved = JSON.parse(raw);
    if (
      !saved ||
      typeof saved.blind !== "boolean" ||
      !Number.isSafeInteger(saved.nextAt)
    )
      return null;
    const suite = saved.blind ? holdout : dev;
    if (
      !Array.isArray(saved.rows) ||
      !saved.rows.length ||
      saved.rows.length > suite.length
    )
      return null;
    for (const [i, row] of saved.rows.entries()) {
      if (
        row?.id !== suite[i].id ||
        !Number.isInteger(row.status) ||
        !Number.isFinite(row.durationMs) ||
        row.durationMs < 0
      )
        return null;
      if (row.status !== 200) {
        if (row.plan !== undefined) return null;
        continue;
      }
      const plan = row.plan;
      if (
        !plan ||
        typeof plan.model !== "string" ||
        !Number.isFinite(plan.latencyMs) ||
        plan.latencyMs < 0 ||
        !["ticket", "log", "email"].includes(plan.kind) ||
        !["P1", "P2", "P3"].includes(plan.priority) ||
        ![
          "none",
          "webhook",
          "email_draft",
          "slack_notification",
          "pagerduty_incident",
        ].includes(plan.action)
      )
        return null;
    }
    return saved;
  } catch {
    return null;
  }
}
