"use client";
import { useEffect, useState } from "react";
import { ArrowUpRight } from "lucide-react";
import execution from "@/lib/execution.json";
import snapshot from "@/lib/scale.json";
import { repo } from "@/lib/scenarios";
import Performance from "./performance";
import Triage from "./triage";
const { matrix, crash, replay } = snapshot;
const drills = {
  before: "Publisher stopped before sending",
  after: "Publisher lost its confirmation",
  worker: "Worker stopped during planning",
  receiver: "Worker stopped after a mock webhook reached the receiver",
};
const faultGroups = {
  ack: "Provider acknowledgments",
  approval: "Approval handling",
  budget: "Retry limits",
  http: "HTTP errors",
  uncertain: "Ambiguous delivery",
  validation: "Invalid tool inputs",
};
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

type View = "performance" | "triage" | "reliability";
export default function Benchmarks({
  focus,
  view,
}: {
  focus: string;
  view: View;
}) {
  return (
    <div className="bench">
      <div className="heading">
        <div>
          <h1>Benchmarks</h1>
          <p>
            Inspect the queue under load, replay failures or compare triage
            decisions. Results come from saved runs.
          </p>
        </div>
      </div>
      <div className="switch">
        <button
          aria-pressed={view === "performance"}
          onClick={() => (window.location.hash = "benchmarks")}
        >
          Performance
        </button>
        <button
          aria-pressed={view === "reliability"}
          onClick={() => (window.location.hash = "reliability")}
        >
          Executor reliability
        </button>
        <button
          aria-pressed={view === "triage"}
          onClick={() => (window.location.hash = "triage")}
        >
          AI triage
        </button>
      </div>
      {view === "performance" ? (
        <Performance />
      ) : view === "triage" ? (
        <Triage />
      ) : (
        <Reliability focus={focus} />
      )}
    </div>
  );
}

function Reliability({ focus }: { focus: string }) {
  const [filter, setFilter] = useState("all");
  useEffect(() => {
    if (!focus || !cases.some((c) => c.id === focus)) return;
    setFilter("all");
    requestAnimationFrame(() =>
      document
        .getElementById("record-" + focus)
        ?.scrollIntoView({ block: "center" }),
    );
  }, [focus]);
  const rows = cases.filter((c) => filter === "all" || c.group === filter);
  return (
    <section className="card report">
      <div className="inlineTitle">
        <h2>Executor reliability</h2>
        <a
          className="textlink"
          href={repo + "/tree/main/benchmarks/reliability"}
          target="_blank"
          rel="noreferrer"
        >
          Method <ArrowUpRight />
        </a>
      </div>
      <p>
        The Python service used synthetic inputs and mock HTTP responses.
        Stopping after an ambiguous delivery counts as a pass. Replays used
        PostgreSQL with up to 20 concurrent sessions.
      </p>
      <div className="metrics">
        <div>
          <span>Delivery checks</span>
          <b>
            {summary.passed + matrix.summary.passed} /{" "}
            {summary.total + matrix.summary.total}
          </b>
        </div>
        <div>
          <span>Replays blocked</span>
          <b>{replay.correct_suppressions.toLocaleString("en-US")}</b>
        </div>
        <div>
          <span>Duplicate sends</span>
          <b>{replay.duplicate_sends}</b>
        </div>
        <div>
          <span>Process crash tests</span>
          <b>{crash.length}</b>
        </div>
      </div>
      <details className="audit">
        <summary>What happened when a process stopped?</summary>
        <div className="table">
          <table>
            <thead>
              <tr>
                <th>Interruption</th>
                <th>After recovery</th>
                <th>Observation</th>
              </tr>
            </thead>
            <tbody>
              {crash.map((d) => (
                <tr key={d.cut}>
                  <td>{drills[d.cut as keyof typeof drills]}</td>
                  <td>{d.automatic_recovery_status ?? d.final_run_status}</td>
                  <td>
                    {d.cut === "receiver"
                      ? "Repeat send blocked"
                      : d.observed_events.received +
                        " received · " +
                        d.tool_records +
                        " tool record"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p>
          After a crash during delivery the system stopped for manual review.
          Retrying and approving the same action still produced only one request
          to the mock receiver.{" "}
          <a className="textlink" href={repo + "/tree/main/benchmarks/crash"}>
            Crash experiments <ArrowUpRight />
          </a>
        </p>
      </details>
      <details className="audit">
        <summary>
          Inspect {matrix.summary.total} additional fault cases and{" "}
          {replay.originals} original notifications
        </summary>
        <div className="table">
          <table>
            <thead>
              <tr>
                <th>Fault</th>
                <th>Passed</th>
                <th>Mock HTTP attempts</th>
              </tr>
            </thead>
            <tbody>
              {Object.entries(matrix.groups).map(([k, v]) => (
                <tr key={k}>
                  <td>{faultGroups[k as keyof typeof faultGroups]}</td>
                  <td>
                    {v.passed} / {v.total}
                  </td>
                  <td>{v.mock_http_attempts}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p>
          For {replay.originals} original sends,{" "}
          {replay.in_flight_replays.toLocaleString("en-US")} replays arrived
          while the first send was in progress and{" "}
          {replay.settled_replays.toLocaleString("en-US")} after it settled.
          Changing the run, payload or destination creates a different action
          that can send again.
        </p>
      </details>
      <section className="investigation">
        <h3>Original {summary.total} delivery cases</h3>
        <p>
          These SQLite traces power the sandbox. Times exclude model calls,
          network time and retry delays.
        </p>
      </section>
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
    </section>
  );
}
