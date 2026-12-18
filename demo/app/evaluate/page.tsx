"use client";

import { useEffect, useRef, useState } from "react";
import suite from "../../lib/triage.json";
import { grade, summarize, type Observation } from "../../lib/score";

export default function Evaluate() {
  const [rows, setRows] = useState<Observation[]>([]);
  const [running, setRunning] = useState(false);
  const stopped = useRef(true);
  const report = summarize(suite, rows);
  useEffect(
    () => () => {
      stopped.current = true;
    },
    [],
  );
  async function run() {
    if (!stopped.current) return;
    stopped.current = false;
    setRunning(true);
    const results = rows.slice();
    for (const item of suite.slice(rows.length)) {
      if (stopped.current) break;
      const before = performance.now();
      const row: Observation = { id: item.id, status: 0, durationMs: 0 };
      try {
        const res = await fetch("/api/plan", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ input: item.input }),
          signal: AbortSignal.timeout(26000),
        });
        row.status = res.status;
        const data = await res.json();
        if (res.ok) {
          const { kind, priority, action, model, latencyMs } = data;
          row.plan = { kind, priority, action, model, latencyMs };
        }
      } catch {
        row.status = 0;
      }
      row.durationMs = Math.round(performance.now() - before);
      results.push(row);
      setRows(results.slice());
      if (results.length < suite.length && !stopped.current) {
        await new Promise((resolve) =>
          setTimeout(resolve, Math.max(0, 13000 - row.durationMs)),
        );
      }
    }
    stopped.current = true;
    setRunning(false);
  }
  const json = JSON.stringify(rows);
  return (
    <main className="wrap evaluation">
      <a className="textlink" href="/#benchmarks">
        ← Back to benchmarks
      </a>
      <h1>AI triage evaluation</h1>
      <p>
        One model call per synthetic incident, paced 13 seconds apart. Keep this
        tab open for about 11 minutes. No actions leave the sandbox. Unavailable
        requests count as misses.
      </p>
      <div className="row">
        {!running && rows.length < suite.length && (
          <button className="primary" onClick={run}>
            {rows.length ? "Resume" : "Run 50 cases"}
          </button>
        )}
        {running && (
          <button
            className="secondary"
            onClick={() => {
              stopped.current = true;
            }}
          >
            Pause after this case
          </button>
        )}
        <strong role="status">
          {rows.length} of {suite.length} evaluated · {report.all} exact matches
        </strong>
        {rows.length > 0 && (
          <a
            className="textlink"
            download="triage-run.json"
            href={
              "data:application/json;charset=utf-8," + encodeURIComponent(json)
            }
          >
            Download JSON
          </a>
        )}
      </div>
      <details>
        <summary>View raw observations</summary>
        <pre>{json}</pre>
      </details>
      {rows.map((r, i) => (
        <div className="evalrow" key={r.id}>
          <b>{r.id}</b> · {grade(suite[i], r).correct ? "Match" : "Miss"} ·{" "}
          {r.plan
            ? [
                r.plan.kind,
                r.plan.priority,
                r.plan.action,
                r.plan.latencyMs + " ms",
              ].join(" · ")
            : "Request failed (" + r.status + ")"}
        </div>
      ))}
    </main>
  );
}
