"use client";
import { useState } from "react";
import { ArrowUpRight } from "lucide-react";
import snapshot from "@/lib/scale.json";
import { repo } from "@/lib/scenarios";

const { comparisons, paced } = snapshot;
const format = (x: number, digits = 0) =>
  x.toLocaleString("en-US", { maximumFractionDigits: digits });
const delay = (ms: number) =>
  ms < 1000 ? format(ms, 1) + " ms" : format(ms / 1000, 2) + " s";
const time = (s: number) =>
  Math.floor(s / 60) + ":" + String(Math.floor(s % 60)).padStart(2, "0");
const runTrace = (samples: typeof snapshot.samples) =>
  samples.map((r, i) => {
    const prev = samples[i - 1];
    const rate =
      prev && r.s > prev.s
        ? (r.completed - prev.completed) / (r.s - prev.s)
        : null;
    return { ...r, rate };
  });
const series = {
  queued: {
    title: "Queue depth",
    unit: "jobs",
    desc: "Runs waiting in PostgreSQL. Some are already in Redis. Adding the two queues would count the same job twice.",
  },
  rate: {
    title: "Throughput",
    unit: "jobs/s",
    desc: "Change in completed runs between successive database samples, divided by the elapsed time.",
  },
  api_p95_ms: {
    title: "API p95",
    unit: "ms",
    desc: "95th percentile of submission times in each interval. Sampling stops when no more requests finish.",
  },
};
type Metric = keyof typeof series;

function Trace({ samples }: { samples: typeof snapshot.samples }) {
  const trace = runTrace(samples);
  const [key, setKey] = useState<Metric>("queued");
  const [cursor, setCursor] = useState<number | null>(null);
  const items = trace.filter((r) => r[key] !== null);
  const peak = items.reduce(
    (best, r, i) => (r[key]! > items[best][key]! ? i : best),
    0,
  );
  const top = Math.max(1, Math.ceil(items[peak][key]!));
  const duration = items.at(-1)!.s;
  const idx = cursor === null ? peak : Math.min(cursor, items.length - 1);
  const current = items[idx];
  const x = (s: number) => (1000 * s) / duration;
  const y = (v: number) => 188 - (v / top) * 180;
  const points = items.map((r) => x(r.s) + "," + y(r[key]!)).join(" ");
  const move = (e: React.PointerEvent<SVGSVGElement>) => {
    const box = e.currentTarget.getBoundingClientRect();
    const t = (duration * (e.clientX - box.left)) / box.width;
    setCursor(
      items.reduce(
        (best, r, i) =>
          Math.abs(r.s - t) < Math.abs(items[best].s - t) ? i : best,
        0,
      ),
    );
  };
  return (
    <div className="history">
      <div className="tracehead">
        <div>
          <h3>{series[key].title}</h3>
          <span>
            {cursor === null ? "Sampled peak" : "At " + time(current.s)} ·{" "}
            <strong>
              {format(current[key]!, 1)} {series[key].unit}
            </strong>
            {cursor === null && " at " + time(current.s)}
          </span>
        </div>
        <div className="filters">
          {(Object.keys(series) as Metric[]).map((k) => (
            <button
              key={k}
              aria-pressed={k === key}
              onClick={() => {
                setKey(k);
                setCursor(null);
              }}
            >
              {series[k].title}
            </button>
          ))}
        </div>
      </div>
      <div className="plot">
        <div className="ticks">
          {[1, 0.75, 0.5, 0.25, 0].map((p) => (
            <span key={p}>{format(top * p)}</span>
          ))}
        </div>
        <div className="chartbox">
          <svg
            viewBox="0 0 1000 200"
            preserveAspectRatio="none"
            role="img"
            aria-label={
              series[key].title +
              " over time. Peak " +
              format(top) +
              " " +
              series[key].unit
            }
            onPointerMove={move}
            onPointerDown={move}
            onPointerLeave={(e) => {
              if (e.pointerType === "mouse") setCursor(null);
            }}
          >
            <defs>
              <linearGradient id="fill" x1="0" y1="0" x2="0" y2="1">
                <stop stopColor="#415dde" stopOpacity=".20" />
                <stop offset="1" stopColor="#415dde" stopOpacity=".015" />
              </linearGradient>
            </defs>
            {[8, 53, 98, 143, 188].map((h) => (
              <line
                key={h}
                x1="0"
                x2="1000"
                y1={h}
                y2={h}
                vectorEffect="non-scaling-stroke"
                stroke="#e5eaf2"
                strokeWidth="1"
              />
            ))}
            <polygon
              points={x(items[0].s) + ",188 " + points + " 1000,188"}
              fill="url(#fill)"
            />
            <polyline
              points={points}
              vectorEffect="non-scaling-stroke"
              stroke="#364fda"
              strokeWidth="2.2"
              strokeLinejoin="round"
              fill="none"
            />
            <line
              x1={x(current.s)}
              x2={x(current.s)}
              y1="5"
              y2="188"
              stroke="#243862"
              strokeDasharray="4 4"
              vectorEffect="non-scaling-stroke"
            />
          </svg>
          <div
            className="mark"
            style={{
              left: (100 * current.s) / duration + "%",
              top: y(current[key]!) / 2 + "%",
            }}
          />
          <div className="axis">
            {[0, 0.25, 0.5, 0.75, 1].map((p) => (
              <span key={p}>{time(duration * p)}</span>
            ))}
          </div>
          <input
            type="range"
            aria-label="Inspect elapsed time"
            min={0}
            max={items.length - 1}
            value={idx}
            aria-valuetext={
              time(current.s) +
              " · " +
              format(current[key]!, 1) +
              " " +
              series[key].unit
            }
            onChange={(e) => setCursor(+e.target.value)}
          />
        </div>
      </div>
      <div className="reading">
        <span>{time(current.s)} elapsed</span>
        <span>{format(current.responses)} responses</span>
        <span>{format(current.completed)} completed</span>
        <span>{format(current.queued)} queued</span>
        <span>{format(current.broker_depth)} in Redis</span>
      </div>
      <p>
        {series[key].desc} Drag the slider or use the arrow keys to inspect each
        sample.
      </p>
    </div>
  );
}

export default function Performance() {
  const [initial, setInitial] = useState(false);
  const { setup, summary, samples } = initial ? snapshot.first : snapshot;
  const issues = setup.jobs - summary.completed_accepted;
  const top = Math.max(...comparisons.flatMap((r) => [r.direct, r.outbox]));
  return (
    <section className="card report performance">
      <div className="inlineTitle">
        <h2>Queue performance</h2>
        <a
          className="textlink"
          href={repo + "/tree/main/load_tests"}
          target="_blank"
          rel="noreferrer"
        >
          Method <ArrowUpRight />
        </a>
      </div>
      <p>
        Recorded load test · {setup.clients} clients, {setup.observed_workers}{" "}
        Celery processes and {setup.api_workers} API processes on one machine.
        Each synthetic job parsed a single log entry. No model inference or
        external notifications.
      </p>
      <div className="pick">
        <div className="filters">
          <button aria-pressed={!initial} onClick={() => setInitial(false)}>
            Revised submission
          </button>
          <button aria-pressed={initial} onClick={() => setInitial(true)}>
            First run
          </button>
        </div>
        <span>
          {initial
            ? "Insert, then update the run"
            : "Insert the run directly as queued"}{" "}
          · {time(summary.total_s)} total
        </span>
      </div>
      <div className="metrics">
        <div>
          <span>Jobs completed</span>
          <b>{format(summary.completed_accepted)}</b>
        </div>
        <div>
          <span>Jobs per second</span>
          <b>{format(summary.completed_per_s, 2)}</b>
        </div>
        <div>
          <span>Submission p95</span>
          <b>{format(summary.api.p95_ms)} ms</b>
        </div>
        <div>
          <span>Unfinished or rejected</span>
          <b className={issues ? "red" : "green"}>{format(issues)}</b>
        </div>
      </div>
      <Trace key={String(initial)} samples={samples} />
      <details className="audit">
        <summary>Compare both 100,000-job runs</summary>
        <div className="table">
          <table>
            <thead>
              <tr>
                <th>Submission</th>
                <th>Jobs/s</th>
                <th>API p95</th>
                <th>Result p95</th>
                <th>Peak queued</th>
              </tr>
            </thead>
            <tbody>
              {[snapshot.first.summary, snapshot.summary].map((s, i) => (
                <tr key={i}>
                  <td>{i === 0 ? "First run" : "Revised"}</td>
                  <td>{format(s.completed_per_s, 2)}</td>
                  <td>{format(s.api.p95_ms)} ms</td>
                  <td>{format(s.submit_to_result.p95_ms / 1000, 2)} s</td>
                  <td>{format(s.peak_queued)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p>
          The revised API writes a queued run and a dispatch record together,
          skipping one database update. These are two individual runs on a
          shared host. The timeline includes final checks for an empty queue
          after the last completion.
        </p>
      </details>
      <section className="investigation">
        <div className="inlineTitle">
          <h3>How much traffic can the API handle?</h3>
          <a
            className="textlink"
            href={repo + "/blob/main/load_tests/pacing.md"}
            target="_blank"
            rel="noreferrer"
          >
            Timing method <ArrowUpRight />
          </a>
        </div>
        <p>
          In four separate tests, 100 clients shared a schedule for three
          minutes. The peak counts requests actually in flight. Timing from the
          scheduled arrival includes delays while clients were busy.
        </p>
        <div className="table">
          <table>
            <thead>
              <tr>
                <th>Offered / s</th>
                <th>Completed / s</th>
                <th>Peak in flight</th>
                <th>HTTP p95</th>
                <th>Scheduled to reply p95</th>
                <th>Scheduled to result p95</th>
              </tr>
            </thead>
            <tbody>
              {paced.map((r) => (
                <tr key={r.rate}>
                  <td>{r.rate}</td>
                  <td>{format(r.throughput, 2)}</td>
                  <td>{r.active}</td>
                  <td>{delay(r.api)}</td>
                  <td>{delay(r.reply)}</td>
                  <td>{delay(r.result)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
      <div className="findings">
        <section>
          <h3>Where time went</h3>
          <p>
            The API took {format(summary.submit_s, 1)} seconds to handle the
            batch. The last result followed {format(summary.drain_s, 1)} seconds
            later. The p95 submission target was 200 ms.
          </p>
          <div className="table">
            <table>
              <thead>
                <tr>
                  <th>Elapsed from submit</th>
                  <th>p50</th>
                  <th>p95</th>
                  <th>p99</th>
                </tr>
              </thead>
              <tbody>
                {[
                  ["API reply", summary.api],
                  ["Task start", summary.submit_to_fixture_start],
                  ["Result", summary.submit_to_result],
                ].map(([k, t]) => {
                  if (typeof t === "string") return null;
                  return (
                    <tr key={String(k)}>
                      <td>{String(k)}</td>
                      {[t.p50_ms, t.p95_ms, t.p99_ms].map((ms, i) => (
                        <td key={i}>
                          {ms < 1000
                            ? format(ms) + " ms"
                            : format(ms / 1000, 2) + " s"}
                        </td>
                      ))}
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          <p>
            {format(summary.duplicate_executions)} duplicate executions ·{" "}
            {format(summary.wrong_output)} wrong outputs ·{" "}
            {format(summary.missing_completions)} accepted jobs without a
            result.
          </p>
        </section>
        <section>
          <h3>What changed with more workers?</h3>
          <p>
            Separate 1,000-job runs at 100 clients, before the final submission
            change. The new version also changed database pooling and worker
            event loops. Each bar shows completed jobs per second.
          </p>
          <div className="legend">
            <span>Direct publish</span>
            <span>Outbox</span>
          </div>
          {comparisons.map((r) => (
            <div key={r.workers} className="bars">
              <span>
                {r.workers} {r.workers === 1 ? "worker" : "workers"}
              </span>
              <div>
                {[r.direct, r.outbox].map((v, i) => (
                  <div className="barline" key={i}>
                    <span style={{ width: (80 * v) / top + "%" }} />
                    <b>{format(v, 1)}</b>
                  </div>
                ))}
              </div>
            </div>
          ))}
        </section>
      </div>
    </section>
  );
}
