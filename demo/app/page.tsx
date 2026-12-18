"use client";

import { useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowRight,
  ArrowUpRight,
  BarChart3,
  BellRing,
  Blocks,
  Check,
  ChevronDown,
  CirclePause,
  CodeXml,
  Database,
  FileText,
  GitBranch,
  Inbox,
  Loader2,
  Mail,
  MessageSquare,
  Package,
  PencilLine,
  RotateCcw,
  Route,
  ShieldCheck,
  ShoppingBag,
  Sparkles,
  Webhook,
  X,
  Zap,
} from "lucide-react";
import {
  faults,
  labels,
  receipt,
  repo,
  scenarios,
  type Fault,
  type Scenario,
} from "@/lib/scenarios";
import Benchmarks from "./benchmarks";
import Revision from "./revision";
import { routeIncident, combine } from "@/lib/router";
import type { Proposal } from "@/lib/gateway";

const icons = [ShoppingBag, Database, Package, Mail];
const actionIcons = {
  pagerduty_incident: BellRing,
  slack_notification: MessageSquare,
  webhook: Webhook,
  email_draft: Mail,
  none: CirclePause,
};
const sources = {
  ticket: "Support ticket",
  email: "Customer email",
  log: "System log",
};
const steps = ["Intake", "Triage", "Approval", "Outcome"];
const outcomeText: Record<string, string> = {
  accepted:
    "The receiver acknowledged the request. This does not confirm that a person saw it or resolved the incident.",
  rejected:
    "The receiver did not accept the request. Inspect the response before trying a different action.",
  unknown:
    "The request may have arrived. Retrying could send a duplicate, so the worker stops and asks you to verify the destination.",
  not_sent:
    "The connection never opened. The worker used its full retry budget and stopped without an acknowledgment.",
};
const outcomes: Record<string, string> = {
  accepted: "Request accepted",
  unknown: "Delivery unknown",
  rejected: "Request rejected",
  not_sent: "Retry limit reached",
};

function Sandbox() {
  const [choice, choose] = useState(0);
  const [custom, setCustom] = useState("");
  const [source, setSource] = useState<Scenario["kind"] | "auto">("auto");
  const [raw, setRaw] = useState<Proposal | null>(null);
  const [proposal, setProposal] = useState<Scenario | null>(null);
  const [stage, setStage] = useState(2);
  const [fault, setFault] = useState<Fault>("recovery");
  const [verdict, decide] = useState<"approved" | "rejected" | null>(null);
  const [failure, setFailure] = useState("");
  const [pending, setPending] = useState(false);
  const [replay, setReplay] = useState(false);
  const panel = useRef<HTMLDivElement>(null);
  const editor = useRef<HTMLTextAreaElement>(null);
  const controller = useRef<AbortController | null>(null);
  useEffect(() => () => controller.current?.abort(), []);

  const sample = scenarios[choice];
  const suggested = sample ?? proposal;
  const [revision, revise] = useState<Scenario | null>(null);
  const [editing, setEditing] = useState(false);
  const item =
    revision ??
    (proposal && source !== "auto" ? { ...proposal, kind: source } : suggested);
  const Original = suggested ? actionIcons[suggested.action] : Inbox;
  const isCustom = choice === scenarios.length;
  const draft = item?.action === "email_draft";
  const hold = item?.action === "none";
  const result = item && receipt(item.action, fault);
  const rejected = verdict === "rejected";
  const done = verdict !== null;
  const delivered = verdict === "approved" && result;
  const issue = delivered && result.outcome !== "accepted";
  const state = !done
    ? "Awaiting review"
    : rejected
      ? "Declined"
      : draft
        ? "Draft ready"
        : hold
          ? "On hold"
          : issue
            ? "Check outcome"
            : "Accepted";
  const Action = item ? actionIcons[item.action] : Inbox;

  function reset() {
    decide(null);
    setStage(2);
    setReplay(false);
  }
  function select(index: number, value = "") {
    controller.current?.abort();
    setPending(false);
    choose(index);
    reset();
    revise(null);
    setEditing(false);
    setRaw(null);
    setProposal(null);
    setCustom(value);
    setSource(value && item ? item.kind : "auto");
    setFailure("");
    setFault("recovery");
    if (index === scenarios.length)
      requestAnimationFrame(() => editor.current?.focus());
  }
  function show(v: "approved" | "rejected") {
    decide(v);
    setStage(3);
    requestAnimationFrame(() => panel.current?.focus({ preventScroll: true }));
  }
  function localPlan() {
    const input = custom.trim();
    if (!input || pending) return;
    reset();
    setFailure("");
    setEditing(false);
    revise(null);
    setRaw(null);
    setProposal({ ...routeIncident(input).proposal, input });
    requestAnimationFrame(() =>
      panel.current?.scrollIntoView({ block: "nearest" }),
    );
  }
  async function plan() {
    if (!custom.trim() || pending) return;
    const request = new AbortController();
    controller.current = request;
    setPending(true);
    setFailure("");
    reset();
    revise(null);
    setEditing(false);
    setRaw(null);
    setProposal(null);
    try {
      const r = await fetch("/api/plan", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ input: custom.trim() }),
        signal: AbortSignal.any([request.signal, AbortSignal.timeout(24000)]),
      });
      const data = await r.json();
      if (request.signal.aborted) return;
      if (!r.ok) {
        setFailure(data.error || "AI planning failed. Try a sample incident.");
        return;
      }
      const input = custom.trim();
      setRaw(data);
      setProposal({
        ...combine(routeIncident(input), data as Proposal),
        input,
      });
      requestAnimationFrame(() =>
        panel.current?.scrollIntoView({ block: "nearest" }),
      );
    } catch {
      if (!request.signal.aborted)
        setFailure(
          "Could not reach the planner. Try again or open a sample incident.",
        );
    } finally {
      if (!request.signal.aborted) setPending(false);
    }
  }

  return (
    <>
      <div className="heading">
        <div>
          <h1>Workflow sandbox</h1>
          <p>
            Trace an incident, review the proposed action and test what happens
            when delivery fails.
          </p>
        </div>
        <a href="#benchmarks" className="textlink compact">
          <BarChart3 /> View results <ArrowRight />
        </a>
      </div>
      <div className="workspace">
        <aside>
          <section className="card menu">
            <h2>Scenarios</h2>
            <div className="scenarioList">
              {scenarios.map((s, i) => {
                const Icon = icons[i];
                return (
                  <button
                    key={s.title}
                    aria-pressed={choice === i}
                    className="scenario"
                    onClick={() => select(i)}
                  >
                    <Icon />
                    <span>
                      {s.title}
                      <small>{sources[s.kind]}</small>
                    </span>
                    <span className={"priority " + s.priority}>
                      {s.priority}
                    </span>
                  </button>
                );
              })}
            </div>
            <button
              className="custom"
              aria-pressed={isCustom}
              onClick={() => select(scenarios.length, custom)}
            >
              <Sparkles /> Try your own input <ArrowUpRight />
            </button>
          </section>
          <section className="guide">
            <ShieldCheck />
            <div>
              <b>Safe to experiment</b>
              <p>
                Samples use prepared plans. For custom inputs, try AI or local
                rules. All deliveries are simulated.
              </p>
            </div>
          </section>
        </aside>
        <section className="card console">
          {!item ? (
            <div className="compose">
              <div className="mini">
                <Sparkles /> AI planner
              </div>
              <h2>What happened?</h2>
              <p>
                Use a fictional issue with no personal data or secrets. Generate
                plan sends it to a model through Vercel AI Gateway. Local rules
                keep it in this tab.
              </p>
              <label className="sourceChoice">
                Input type
                <select
                  aria-label="Known input type"
                  disabled={pending}
                  value={source}
                  onChange={(e) => setSource(e.target.value as typeof source)}
                >
                  <option value="auto">Detect automatically</option>
                  <option value="ticket">Support ticket</option>
                  <option value="email">Customer email</option>
                  <option value="log">System log</option>
                </select>
              </label>
              <textarea
                ref={editor}
                aria-label="Incident description"
                maxLength={1600}
                disabled={pending}
                value={custom}
                onChange={(e) => setCustom(e.target.value)}
                placeholder="Example: All file uploads are timing out in two regions. The status page still says everything is healthy."
              />
              <div className="actions">
                <small>{custom.length} / 1,600</small>
                <button
                  className="secondary"
                  onClick={localPlan}
                  disabled={!custom.trim() || pending}
                >
                  Use local rules
                </button>
                <button
                  className="primary"
                  onClick={plan}
                  disabled={!custom.trim() || pending}
                >
                  {pending ? <Loader2 className="spin" /> : <Sparkles />}
                  {pending ? "Planning…" : "Generate plan"}
                </button>
              </div>
              {failure && (
                <p role="alert" className="warning">
                  {failure}
                </p>
              )}
            </div>
          ) : (
            <>
              <div className="consoleHead">
                <div>
                  <span className="overline">
                    {revision
                      ? "Reviewer edit"
                      : item.model
                        ? "Assisted triage"
                        : proposal
                          ? "Local rules"
                          : "Sample plan"}{" "}
                    · {sources[item.kind]}
                    {proposal &&
                      !revision &&
                      source !== "auto" &&
                      " (you selected)"}
                  </span>
                  <h2>{item.title}</h2>
                </div>
                <div
                  role="status"
                  className={
                    "state " +
                    (!done
                      ? "waiting"
                      : rejected
                        ? "neutral"
                        : issue
                          ? "risk"
                          : "ok")
                  }
                >
                  <span />
                  {state}
                </div>
              </div>
              <div className="pipeline" aria-label="Workflow steps">
                {steps.map((name, i) => {
                  const Icon = [
                    FileText,
                    Route,
                    ShieldCheck,
                    done && issue
                      ? AlertTriangle
                      : done && rejected
                        ? X
                        : Action,
                  ][i];
                  const complete =
                    i < 2 ||
                    (done &&
                      !(i === 3 && (issue || rejected)) &&
                      !(i === 2 && rejected));
                  return (
                    <button
                      key={name}
                      className={
                        "step " +
                        (complete ? "finished " : "") +
                        (stage === i ? "selected " : "") +
                        (i === 3 && !done ? "future" : "")
                      }
                      aria-pressed={stage === i}
                      onClick={() => {
                        setEditing(false);
                        setStage(i);
                      }}
                      disabled={i === 3 && !done}
                    >
                      <span className="stepIcon">
                        <Icon />
                        {complete && (
                          <i>
                            <Check />
                          </i>
                        )}
                      </span>
                      <strong>{name}</strong>
                      <small>
                        {
                          [
                            sources[item.kind],
                            item.priority + " priority",
                            done
                              ? rejected
                                ? "Declined"
                                : hold
                                  ? "Held"
                                  : "Approved"
                              : "Your decision",
                            done
                              ? rejected
                                ? "Cancelled"
                                : hold
                                  ? "No action"
                                  : issue
                                    ? "Stopped"
                                    : "Recorded"
                              : "Pending",
                          ][i]
                        }
                      </small>
                    </button>
                  );
                })}
              </div>

              <div className="detail" ref={panel} tabIndex={-1}>
                {stage === 0 && (
                  <>
                    <h3>Original request</h3>
                    <pre className="input">{item.input}</pre>
                    <div className="actions">
                      <button
                        className="secondary"
                        onClick={() => select(scenarios.length, item.input)}
                      >
                        <PencilLine /> Edit input
                      </button>
                      <button className="primary" onClick={() => setStage(1)}>
                        See triage <ArrowRight />
                      </button>
                    </div>
                  </>
                )}
                {stage === 1 && suggested && (
                  <>
                    <h3>
                      Original triage · {suggested.priority} ·{" "}
                      {sources[suggested.kind]}
                    </h3>
                    <p>{suggested.reason}</p>
                    {proposal && !raw && (
                      <p>
                        Local evidence ·{" "}
                        {routeIncident(proposal.input).evidence.join(" · ")}
                      </p>
                    )}
                    {raw && proposal && (
                      <details className="signals">
                        <summary>
                          {routeIncident(proposal.input).confident
                            ? "Rule decision"
                            : "Model decision with source checks"}{" "}
                          · Compare with AI
                        </summary>
                        <p>
                          Evidence ·{" "}
                          {routeIncident(proposal.input).evidence.join(" · ")}
                        </p>
                        <p>
                          Model alone · {sources[raw.kind]} · {raw.priority} ·{" "}
                          {labels[raw.action]}
                        </p>
                        <p>{raw.reason}</p>
                      </details>
                    )}
                    <div className="payload">
                      <div>
                        <Original />
                        {labels[suggested.action]}
                      </div>
                      {suggested.message}
                    </div>
                    <div className="actions">
                      <small>
                        {suggested.model
                          ? suggested.model +
                            " · " +
                            suggested.latencyMs +
                            " ms"
                          : proposal
                            ? "Local rules · No model call"
                            : "Prepared example"}
                      </small>
                      <button className="primary" onClick={() => setStage(2)}>
                        Review action <ArrowRight />
                      </button>
                    </div>
                  </>
                )}
                {stage === 2 && editing && suggested && (
                  <Revision
                    current={item}
                    suggestion={suggested}
                    save={(plan) => {
                      revise(plan);
                      setEditing(false);
                    }}
                    cancel={() => setEditing(false)}
                  />
                )}
                {stage === 2 && !editing && (
                  <>
                    <div className="inlineTitle">
                      <h3>Review action</h3>
                      <button className="link" onClick={() => setStage(0)}>
                        <FileText /> View input
                      </button>
                    </div>
                    {proposal &&
                      !revision &&
                      source !== "auto" &&
                      source !== proposal.kind && (
                        <p className="warning">
                          Using your input type. The planner suggested{" "}
                          {sources[proposal.kind].toLowerCase()}.
                        </p>
                      )}
                    {raw &&
                      proposal &&
                      raw.priority !== proposal.priority &&
                      (raw.priority === "P1" || proposal.priority === "P1") && (
                        <p className="warning" role="alert">
                          Possible critical incident. The model suggested{" "}
                          {raw.priority} and the routing rules suggested{" "}
                          {proposal.priority}. Check the original report before
                          deciding whether to page the on-call team.
                        </p>
                      )}
                    {proposal &&
                      !raw &&
                      !routeIncident(proposal.input).confident &&
                      !revision && (
                        <p className="warning">
                          The local rules found conflicting or incomplete
                          signals. Check the source, priority and action before
                          approval.
                        </p>
                      )}
                    {revision && suggested ? (
                      <p>
                        Reviewer proposal · {sources[item.kind]} ·{" "}
                        {item.priority}. Original proposal ·{" "}
                        {sources[suggested.kind]} · {suggested.priority} ·{" "}
                        {labels[suggested.action]}.
                      </p>
                    ) : (
                      <p>{item.reason}</p>
                    )}
                    <div className="payload">
                      <div>
                        <Action />
                        {labels[item.action]}
                        <code>{item.action}</code>
                        {!done && (
                          <button
                            className="link revise"
                            onClick={() => setEditing(true)}
                          >
                            <PencilLine /> Edit
                          </button>
                        )}
                      </div>
                      {item.message}
                    </div>
                    {result && (
                      <label className="fault">
                        <span>
                          <Zap /> Delivery simulation
                        </span>
                        <span className="selectBox">
                          <select
                            disabled={done}
                            aria-label="Delivery simulation"
                            value={fault}
                            onChange={(e) => setFault(e.target.value as Fault)}
                          >
                            {Object.entries(faults).map(([k, v]) => (
                              <option key={k} value={k}>
                                {v}
                              </option>
                            ))}
                          </select>
                          <ChevronDown />
                        </span>
                      </label>
                    )}
                    <div className="actions">
                      <small>
                        {item.model
                          ? item.model + " · " + item.latencyMs + " ms"
                          : "No external actions"}
                      </small>
                      {!done ? (
                        <div className="buttons">
                          {!hold && (
                            <button
                              className="secondary"
                              onClick={() => show("rejected")}
                            >
                              Decline
                            </button>
                          )}
                          <button
                            className="primary"
                            onClick={() => show("approved")}
                          >
                            {hold
                              ? "Keep on hold"
                              : draft
                                ? "Save draft"
                                : "Approve & simulate"}
                            <ArrowRight />
                          </button>
                        </div>
                      ) : (
                        <button className="primary" onClick={() => setStage(3)}>
                          View outcome <ArrowRight />
                        </button>
                      )}
                    </div>
                  </>
                )}
                {stage === 3 && done && (
                  <>
                    <h3>
                      {rejected
                        ? "Action declined"
                        : draft
                          ? "Draft saved in this view"
                          : hold
                            ? "Held for clarification"
                            : result && outcomes[result.outcome]}
                    </h3>
                    <p>
                      {rejected
                        ? "No attempt was made. The proposal is still available for inspection."
                        : draft
                          ? "The draft stays in this tab. No email was sent and no payment was changed."
                          : hold
                            ? item.message
                            : result && outcomeText[result.outcome]}
                    </p>
                    {delivered && (
                      <>
                        <ol className="trace">
                          {Array.from({ length: result.attempts }, (_, i) => {
                            const retry = i + 1 < result.attempts;
                            return (
                              <li key={i}>
                                <b>Attempt {i + 1}</b>
                                <span>
                                  {retry
                                    ? "Connection failed before sending"
                                    : outcomes[result.outcome]}
                                </span>
                                <code>
                                  {retry
                                    ? "retry after " + 2 ** i + "s"
                                    : result.outcome}
                                </code>
                              </li>
                            );
                          })}
                          {replay && (
                            <li>
                              <b>Repeat</b>
                              <span>
                                Existing record found. No second request.
                              </span>
                              <code>blocked</code>
                            </li>
                          )}
                        </ol>
                        <small>
                          Simulated from{" "}
                          <a href={"#case-" + result.id}>{result.id}</a> in the
                          Python test suite. Backoff waits are skipped.
                        </small>
                      </>
                    )}
                    {draft && !rejected && (
                      <pre className="input">{item.message}</pre>
                    )}
                    <div className="actions">
                      {delivered && (
                        <button
                          className="secondary"
                          disabled={replay}
                          onClick={() => setReplay(true)}
                        >
                          <GitBranch />
                          {replay ? "Duplicate blocked" : "Simulate duplicate"}
                        </button>
                      )}
                      <button className="primary" onClick={reset}>
                        <RotateCcw /> Review again
                      </button>
                    </div>
                  </>
                )}
              </div>
            </>
          )}
        </section>
      </div>
    </>
  );
}

export default function Home() {
  const [hash, setHash] = useState("");
  useEffect(() => {
    const update = () => {
      setHash(window.location.hash);
      if (!window.location.hash.startsWith("#case-")) window.scrollTo(0, 0);
    };
    update();
    window.addEventListener("hashchange", update);
    return () => window.removeEventListener("hashchange", update);
  }, []);
  const bench =
    ["#benchmarks", "#reliability", "#triage"].includes(hash) ||
    hash.startsWith("#case-");
  return (
    <>
      <header>
        <div className="wrap top">
          <a className="brand" href="#sandbox">
            <span />
            Orchestrator
          </a>
          <nav aria-label="Main">
            <a href="#sandbox" aria-current={!bench ? "page" : undefined}>
              <Blocks />
              Sandbox
            </a>
            <a href="#benchmarks" aria-current={bench ? "page" : undefined}>
              <BarChart3 />
              Benchmarks
            </a>
          </nav>
          <a href={repo} target="_blank" rel="noreferrer" className="source">
            <CodeXml /> GitHub <ArrowUpRight />
          </a>
        </div>
      </header>
      <main className="wrap">
        <div hidden={bench}>
          <Sandbox />
        </div>
        {bench && (
          <Benchmarks
            view={
              hash === "#triage"
                ? "triage"
                : hash === "#reliability" || hash.startsWith("#case-")
                  ? "reliability"
                  : "performance"
            }
            focus={hash.startsWith("#case-") ? hash.slice(6) : ""}
          />
        )}
      </main>
      <footer className="wrap">
        <span>
          AI Workflow Orchestrator <span>·</span>{" "}
          <a href="https://yassinekraiem.com">Yassine Kraiem</a>
        </span>
        <a
          href={repo + "/blob/main/docs/reference.md"}
          target="_blank"
          rel="noreferrer"
        >
          Backend reference <ArrowUpRight />
        </a>
      </footer>
    </>
  );
}
