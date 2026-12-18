"use client";

import { useEffect, useState } from "react";
import { ArrowUpRight, ChevronDown } from "lucide-react";
import execution from "@/lib/execution.json";
import suite from "@/lib/triage.json";
import live from "@/lib/run.json";
import { grade, summarize, type Observation } from "@/lib/score";
import { repo } from "@/lib/scenarios";

const modelRun: Observation[] = live;
const report = summarize(suite, modelRun);
const routed = modelRun.filter((row, i) => {
  const s = grade(suite[i], row);
  return s.priority && s.action;
}).length;
const groups = ["all", "delivery", "recovery", "replay", "approval"];
const { summary, cases } = execution;
const tableNames: Record<string, string> = {
  pagerduty_incident: "PagerDuty",
  slack_notification: "Slack",
  webhook: "Webhook",
  none: "Hold",
  email_draft: "Draft",
};
const pretty = (tool: string) => tableNames[tool] ?? tool;
const full = modelRun.length === suite.length;
export default function Benchmarks({ focus }: { focus: string }) {
  const [ai, setAI] = useState(false);
  const [filter, setFilter] = useState("all");
  const [misses, setMisses] = useState(false);
  useEffect(() => {
    if (!focus || !cases.some((c) => c.id === focus)) return;
    setAI(false);
    setFilter("all");
    requestAnimationFrame(() =>
      document
        .getElementById("record-" + focus)
        ?.scrollIntoView({ block: "center" }),
    );
  }, [focus]);
  const rows = cases.filter((c) => filter === "all" || c.group === filter);
  return (
    <div className="bench">
      <div className="heading">
        <div>
          <h1>Benchmarks</h1>
          <p>
            Does the model choose the right action? Does the executor handle it
            safely? These tests measure each separately.
          </p>
        </div>
      </div>
      <div className="switch">
        <button aria-pressed={!ai} onClick={() => setAI(false)}>
          Executor reliability
        </button>
        <button aria-pressed={ai} onClick={() => setAI(true)}>
          AI triage
        </button>
      </div>
      <section className="card report">
        <div className="inlineTitle">
          <h2>{ai ? "AI triage" : "Executor reliability"}</h2>
          <a
            className="textlink"
            href={repo + "/tree/main/benchmarks" + (ai ? "/triage" : "")}
            target="_blank"
            rel="noreferrer"
          >
            Method <ArrowUpRight />
          </a>
        </div>
        <p>
          {ai
            ? "A match requires the right input type, priority and action. The model saw only the request. Every failed request counts as a miss."
            : "The Python executor ran against simulated HTTP responses and SQLite. Correctly stopping after an uncertain delivery counts as a pass. Timings exclude network and backoff."}
        </p>
        <div className="metrics">
          {(ai
            ? [
                [
                  "Exact matches",
                  full ? report.all + " / " + report.total : "—",
                ],
                [
                  "Right action",
                  full ? report.action + " / " + report.total : "—",
                ],
                ["Model p50", report.p50 === null ? "—" : report.p50 + " ms"],
                ["Model p95", report.p95 === null ? "—" : report.p95 + " ms"],
              ]
            : [
                ["Checks passed", summary.passed + " / " + summary.total],
                ["Mock requests", summary.http_attempts],
                ["Local p50", summary.p50_ms.toFixed(1) + " ms"],
                ["Local p95", summary.p95_ms.toFixed(1) + " ms"],
              ]
          ).map(([k, v]) => (
            <div key={k}>
              <span>{k}</span>
              <b>{v}</b>
            </div>
          ))}
        </div>
        {ai ? (
          <>
            <p>
              {full
                ? "Source type " +
                  report.source +
                  "/50 · Priority " +
                  report.priority +
                  "/50 · Gateway timings cover " +
                  report.timed +
                  " valid responses. The first four inputs also appeared in a formatting check."
                : "Run the frozen set of 50 synthetic inputs to evaluate the model."}
            </p>
            <p>
              <b>When the input type is known</b> · Priority and action both
              matched in {routed}/{suite.length} cases. This is a separate
              analysis of the same predictions. The model guessed “log” for 39
              requests, including 22 tickets and emails.
            </p>
            <div className="inlineTitle controls">
              <label>
                <input
                  type="checkbox"
                  checked={misses}
                  onChange={(e) => setMisses(e.target.checked)}
                />{" "}
                Show misses only
              </label>
              <a className="textlink" href="/evaluate">
                Run evaluation <ArrowUpRight />
              </a>
            </div>
            {modelRun.map((row, i) => {
              const q = suite[i],
                g = grade(q, row);
              if (misses && g.correct) return null;
              return (
                <details className="answer" key={row.id}>
                  <summary>
                    <code>{row.id}</code>
                    <span>{q.input}</span>
                    <b className={g.correct ? "green" : "red"}>
                      {g.correct ? "Match" : "Miss"}
                    </b>
                    <ChevronDown />
                  </summary>
                  <pre className="input">{q.input}</pre>
                  <p>
                    Expected · {q.kind} · {q.priority} ·{" "}
                    {q.acceptableActions.map(pretty).join(" or ")}
                  </p>
                  <p>
                    Observed ·{" "}
                    {row.plan
                      ? [
                          row.plan.kind,
                          row.plan.priority,
                          pretty(row.plan.action),
                          row.plan.latencyMs + " ms",
                        ].join(" · ")
                      : "Request failed (" + row.status + ")"}
                  </p>
                </details>
              );
            })}
          </>
        ) : (
          <>
            <div className="filters">
              {groups.map((g) => (
                <button
                  key={g}
                  aria-pressed={filter === g}
                  onClick={() => setFilter(g)}
                >
                  {g}
                </button>
              ))}
            </div>
            <div className="table">
              <table>
                <thead>
                  <tr>
                    <th>Case</th>
                    <th>Tool</th>
                    <th>Outcome</th>
                    <th>Attempts</th>
                    <th>Time</th>
                    <th>Check</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((r) => (
                    <tr
                      key={r.id}
                      id={"record-" + r.id}
                      className={focus === r.id ? "highlight" : ""}
                    >
                      <td>
                        <code>{r.id}</code>
                      </td>
                      <td>{pretty(r.tool)}</td>
                      <td>{r.outcome.replaceAll("_", " ")}</td>
                      <td>{r.attempts}</td>
                      <td>{r.latency_ms.toFixed(1)} ms</td>
                      <td className={r.passed ? "green" : "red"}>
                        {r.passed ? "Pass" : "Fail"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
      </section>
    </div>
  );
}
