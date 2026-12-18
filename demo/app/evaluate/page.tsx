"use client";

import { useEffect, useRef, useState } from "react";
import development from "../../lib/triage.json";
import holdout from "../../lib/holdout.json";
import { readCheckpoint, checkpointKey } from "../../lib/checkpoint";
import { combine, routeIncident } from "../../lib/router";
import { grade, summarize, type Observation } from "../../lib/score";

export default function Evaluate() {
  const [blind, setBlind] = useState(false);
  const suite = blind ? holdout : development;
  const interval = 13000;
  const [rows, setRows] = useState<Observation[]>([]);
  const [running, setRunning] = useState(false);
  const stopped = useRef(true);
  const report = summarize(suite, rows);
  const assisted = rows.map((row, i) =>
    row.plan
      ? { ...row, plan: combine(routeIncident(suite[i].input), row.plan) }
      : row,
  );
  const hybrid = summarize(suite, assisted);
  const nextAt = useRef(0);
  const releaseWait = useRef<null | (() => void)>(null);
  const [storageUnavailable, setStorageUnavailable] = useState(false);
  function pause() {
    stopped.current = true;
    releaseWait.current?.();
  }
  useEffect(() => {
    try {
      const saved = readCheckpoint(
        sessionStorage.getItem(checkpointKey),
        development,
        holdout,
      );
      if (saved) {
        setBlind(saved.blind);
        setRows(saved.rows);
        nextAt.current = Math.min(Date.now() + 60000, saved.nextAt);
      }
    } catch {
      setStorageUnavailable(true);
    }
    return pause;
  }, []);
  function clearSaved() {
    try {
      sessionStorage.removeItem(checkpointKey);
    } catch {
      setStorageUnavailable(true);
    }
    setRows([]);
  }
  async function waitForSlot() {
    const delay = nextAt.current - Date.now();
    if (delay <= 0) return;
    await new Promise<void>((resolve) => {
      const t = setTimeout(resolve, delay);
      releaseWait.current = () => {
        clearTimeout(t);
        resolve();
      };
    });
    releaseWait.current = null;
  }
  async function run() {
    if (!stopped.current) return;
    stopped.current = false;
    setRunning(true);
    const results = rows.slice();
    for (const item of suite.slice(rows.length)) {
      await waitForSlot();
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
      nextAt.current =
        Date.now() +
        (row.status === 429 ? 60000 : Math.max(0, interval - row.durationMs));
      try {
        sessionStorage.setItem(
          checkpointKey,
          JSON.stringify({ blind, rows: results, nextAt: nextAt.current }),
        );
      } catch {
        setStorageUnavailable(true);
      }
    }
    stopped.current = true;
    setRunning(false);
  }
  const json = JSON.stringify(rows);
  return (
    <main className="wrap evaluation">
      <a className="textlink" href="/#triage">
        ← Back to benchmarks
      </a>
      <h1>AI triage evaluation</h1>
      <p>
        Each synthetic incident goes to the model once. The same reply is scored
        with and without routing rules. Failed requests count as misses for
        both. No actions are sent. Keep this tab open for at least{" "}
        {Math.ceil((interval * suite.length) / 60000)} minutes (
        {interval / 1000} seconds between starts). A rate limit adds a
        one-minute pause.
      </p>
      {!rows.length && !running && (
        <div className="row">
          <button
            className="secondary"
            aria-pressed={!blind}
            onClick={() => setBlind(false)}
          >
            Development · 50
          </button>
          <button
            className="secondary"
            aria-pressed={blind}
            onClick={() => setBlind(true)}
          >
            Holdout · 250
          </button>
        </div>
      )}
      <p>
        A match requires the right source, priority and action.{" "}
        {storageUnavailable
          ? "Tab storage is unavailable. Download your progress before leaving."
          : "Progress survives a refresh in this tab. Resume starts with the next incident."}
      </p>
      <div className="row">
        {!running && rows.length < suite.length && (
          <button className="primary" onClick={run}>
            {rows.length ? "Resume" : `Run ${suite.length} cases`}
          </button>
        )}
        {running && (
          <button className="secondary" onClick={pause}>
            Pause after this case
          </button>
        )}
        {rows.length > 0 && !running && (
          <button className="secondary" onClick={clearSaved}>
            Clear results
          </button>
        )}
        <strong role="status">
          {rows.length} of {suite.length} evaluated · {report.all} model matches
          · {hybrid.all} assisted matches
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
          <b>{r.id}</b> · Model {grade(suite[i], r).correct ? "✓" : "×"} ·
          Assisted {grade(suite[i], assisted[i]).correct ? "✓" : "×"} ·{" "}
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
