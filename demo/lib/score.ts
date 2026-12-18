export type TriageCase = {
  id: string; kind: string; priority: string; acceptableActions: string[]; input: string
};
export type Observation = {
  id: string; status: number; durationMs: number;
  plan?: { kind: string; priority: string; action: string; latencyMs: number; model: string };
};

export function grade(c: TriageCase, row: Observation) {
  const plan = row.status === 200 && c.id === row.id ? row.plan : undefined;
  const kind = plan?.kind === c.kind;
  const priority = plan?.priority === c.priority;
  const action = !!plan && c.acceptableActions.includes(plan.action);
  return { kind, priority, action, correct: kind && priority && action };
}

export function summarize(cases: TriageCase[], rows: Observation[]) {
  const scores = cases.map(c => {
    const row = rows.find(item => item.id === c.id);
    return row && grade(c, row);
  });
  const times = rows.filter(r => r.status === 200 && r.plan).map(r => r.plan!.latencyMs).sort((a,b) => a-b);
  return {
    all: scores.filter(s => s?.correct).length,
    total: cases.length,
    source: scores.filter(s => s?.kind).length,
    priority: scores.filter(s => s?.priority).length,
    action: scores.filter(s => s?.action).length,
    timed: times.length,
    p50: times[Math.ceil(times.length * .5) - 1] ?? null,
    p95: times[Math.ceil(times.length * .95) - 1] ?? null,
  };
}
