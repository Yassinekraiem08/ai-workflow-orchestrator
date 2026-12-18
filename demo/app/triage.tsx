"use client";
import { useState } from "react";
import { ArrowUpRight, ChevronDown } from "lucide-react";
import development from "@/lib/triage.json";
import pilot from "@/lib/run.json";
import holdout from "@/lib/holdout.json";
import observations from "@/lib/observations.json";
import {
  grade,
  summarize,
  type Observation,
  type TriageCase,
} from "@/lib/score";
import { repo } from "@/lib/scenarios";
import { routeIncident, combine } from "@/lib/router";

function compare(suite: TriageCase[], rows: Observation[]) {
  const routes = suite.map((q) => routeIncident(q.input));
  const hybrid = rows.map((r, i) =>
    r.plan ? { ...r, plan: combine(routes[i], r.plan) } : r,
  );
  const offline = routes.map((r, i) => ({
    id: suite[i].id,
    status: 200,
    durationMs: 0,
    plan: { ...r.proposal, model: "rules", latencyMs: 0 },
  }));
  const variants = [
    { label: "Model only", rows },
    { label: "Rules only", rows: offline },
    { label: "Assisted", rows: hybrid },
  ].map((v) => ({ ...v, score: summarize(suite, v.rows) }));
  const fixed = rows.filter(
    (r, i) => !grade(suite[i], r).correct && grade(suite[i], hybrid[i]).correct,
  ).length;
  const lost = rows.filter(
    (r, i) => grade(suite[i], r).correct && !grade(suite[i], hybrid[i]).correct,
  ).length;
  return { suite, variants, routes, fixed, lost };
}
const sets = [compare(holdout, observations), compare(development, pilot)];
const show = (r: Observation) =>
  r.plan
    ? [r.plan.kind, r.plan.priority, r.plan.action.replaceAll("_", " ")].join(
        " · ",
      )
    : "Request failed (" + r.status + ")";

export default function Triage() {
  const [set, selectSet] = useState(0);
  const [method, selectMethod] = useState(2);
  const [misses, setMisses] = useState(false);
  const { suite, variants, routes, fixed, lost } = sets[set];
  const { score, rows } = variants[method];
  const { p50, p95, timed } = variants[0].score;
  const percent = (n: number) =>
    ((100 * n) / suite.length).toFixed(1).replace(/\.0$/, "") + "%";
  const unavailable = suite.length - timed;
  return (
    <section className="card report">
      <div className="inlineTitle">
        <h2>Incident triage</h2>
        <a
          className="textlink"
          href={repo + "/tree/main/benchmarks/triage"}
          target="_blank"
          rel="noreferrer"
        >
          Method <ArrowUpRight />
        </a>
      </div>
      <div className="pick">
        <div className="filters">
          {["Holdout · 250", "Development · 50"].map((l, i) => (
            <button
              key={l}
              aria-pressed={set === i}
              onClick={() => {
                selectSet(i);
                selectMethod(i === 0 ? 2 : 0);
                setMisses(false);
              }}
            >
              {l}
            </button>
          ))}
        </div>
        <a className="textlink" href="/evaluate">
          Run evaluation <ArrowUpRight />
        </a>
      </div>
      <p>
        {set === 0
          ? "The routing policy and labels were frozen before this test. The 250 synthetic reports include new wording and conflicting signals."
          : "These 50 examples guided rule design. The first four also appeared in an earlier model formatting check. These results are for development only."}{" "}
        A match requires the source, priority and an acceptable action. The
        model saw only the report text.
      </p>
      <div className="metrics">
        <div>
          <span>{variants[method].label} matches</span>
          <b>
            {score.all} / {score.total}
          </b>
        </div>
        <div>
          <span>Correct action</span>
          <b>{percent(score.action)}</b>
        </div>
        <div>
          <span>Correct priority</span>
          <b>{percent(score.priority)}</b>
        </div>
        <div>
          <span>Correct source</span>
          <b>{percent(score.source)}</b>
        </div>
      </div>
      <div className="table comparison">
        <table>
          <thead>
            <tr>
              <th>Inspect method</th>
              <th>Full match</th>
              <th>Action</th>
              <th>Priority</th>
              <th>Source</th>
            </tr>
          </thead>
          <tbody>
            {variants.map(({ label, score: s }, i) => (
              <tr key={i} aria-selected={method === i}>
                <td>
                  <button
                    className="score-select"
                    aria-pressed={method === i}
                    onClick={() => selectMethod(i)}
                  >
                    {label}
                  </button>
                </td>
                <td>{percent(s.all)}</td>
                <td>
                  {s.action} / {s.total}
                </td>
                <td>
                  {s.priority} / {s.total}
                </td>
                <td>
                  {s.source} / {s.total}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p>
        Assisted triage used explicit source markers, followed the rules on
        strong signals and deferred other decisions to the model. Compared with
        the same raw replies it corrected {fixed} mistakes and introduced {lost}{" "}
        new ones. Rules alone require no model.
      </p>
      <p className="note">
        Nemotron 3.5 Lightning · {timed} valid replies · p50 {p50 ?? "—"} ms ·
        p95 {p95 ?? "—"} ms. {unavailable} failed requests count as misses for
        both model-based methods. Timings cover the gateway call only.
      </p>
      {set === 0 && (
        <p className="warning">
          The model identified 74 of 83 critical reports. Routing rules lowered
          three of them to P2. Review H126, H199 and H236 to see why human
          review still matters.
        </p>
      )}
      <div className="inlineTitle controls">
        <label>
          <input
            type="checkbox"
            checked={misses}
            onChange={(e) => setMisses(e.target.checked)}
          />{" "}
          Show misses only
        </label>
        <span>
          {misses ? suite.length - score.all : suite.length} cases ·{" "}
          {variants[method].label}
        </span>
      </div>
      {misses && score.all === suite.length && (
        <p>No misses for this selection.</p>
      )}
      {rows.map((r, i) => {
        const q = suite[i],
          g = grade(q, r);
        if (misses && g.correct) return null;
        return (
          <details key={q.id} className="answer">
            <summary>
              <code>{q.id}</code>
              <span>{q.input}</span>
              <b className={g.correct ? "green" : "red"}>
                {g.correct ? "Match" : "Miss"}
              </b>
              <ChevronDown />
            </summary>
            <pre className="input">{q.input}</pre>
            <p>
              <b>Expected</b> · {q.kind} · {q.priority} ·{" "}
              {q.acceptableActions
                .map((a) => a.replaceAll("_", " "))
                .join(" or ")}
            </p>
            {variants.map((v) => (
              <p key={v.label}>
                {v.label} · {v.rows[i] ? show(v.rows[i]) : "No observation"}
              </p>
            ))}
            <p className="note">
              {routes[i].evidence.join(" · ")}
              {variants[0].rows[i]?.plan &&
                " · " + variants[0].rows[i].plan?.latencyMs + " ms"}
            </p>
          </details>
        );
      })}
    </section>
  );
}
