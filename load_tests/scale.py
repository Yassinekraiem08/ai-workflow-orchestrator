"""Isolated API → PostgreSQL → Celery/Redis → synthetic log processing benchmark."""

import argparse
import asyncio
import hashlib
import json
import math
import os
import platform
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import sysconfig
import time
from bisect import bisect_right
from collections import Counter
from contextlib import ExitStack, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import NamedTuple

import asyncpg
import httpx
import redis
import redis.asyncio

ROOT = Path(__file__).resolve().parents[1]
HOST = "127.0.0.1"


class Submission(NamedTuple):
    sequence: int
    started_ns: int
    finished_ns: int
    status: str
    run_id: str | None


def free_port():
    with socket.socket() as sock:
        sock.bind((HOST, 0))
        return sock.getsockname()[1]


@contextmanager
def process(folder, name, cmd, **kwargs):
    with (folder / f"{name}.log").open("wb") as log:
        proc = subprocess.Popen(
            cmd, stdout=log, stderr=subprocess.STDOUT, start_new_session=True, **kwargs
        )
        try:
            yield proc
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()


@contextmanager
def isolated_redis(folder):
    """Choose a random password and port. Never accept a provided Redis connection."""
    binary = Path(sysconfig.get_path("purelib")) / "redislite/bin/redis-server"
    if not binary.exists():
        binary = shutil.which("redis-server")
    if not binary:
        raise RuntimeError("Install redislite or redis-server")
    port, password = free_port(), secrets.token_hex(16)
    conf = folder / "redis.conf"
    conf.write_text(f'bind {HOST}\nport {port}\nrequirepass {password}\nsave ""\nappendonly no\n')
    url = f"redis://:{password}@{HOST}:{port}/0"
    with process(folder, "redis", [binary, conf], cwd=folder) as server:
        client = redis.Redis.from_url(url)
        for _ in range(100):
            if server.poll() is not None:
                break
            try:
                available = client.ping()
            except redis.ConnectionError:
                available = False
            if available:
                client.close()
                yield url
                return
            time.sleep(0.05)
        raise RuntimeError("Temporary Redis did not start")


def worker(workers, folder):
    from celery.signals import worker_ready

    from app.core.orchestrator import OrchestratorResult
    from app.db import session
    from app.services import workflow_service
    from app.tools.log_tool import LogAnalysisTool
    from app.utils.enums import RunStatus
    from app.workers import tasks
    from app.workers.celery_app import celery_app

    @worker_ready.connect(weak=False)
    def ready(**kwargs):
        (folder / "ready").touch()

    # A separate append-only record detects duplicate invocations even if a later
    # database update overwrites an earlier completion. Only synthetic IDs go here.
    fd = os.open(folder / "starts", os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    tool = LogAnalysisTool()

    async def scripted(job):
        os.write(fd, f"{job.run_id} {time.time_ns()} {os.getpid()}\n".encode())
        result = await tool.execute({"log_content": job.raw_input})
        if not result.success or result.output["error_count"] != 1:
            raise RuntimeError("Unexpected log analysis")
        output = f"error:{job.raw_input.split()[-1]}"
        if not hasattr(tasks, "run_job"):
            # Before the outbox, run_workflow itself persisted the terminal status.
            async with session.AsyncSessionFactory() as db:
                await workflow_service.update_run_status(
                    db, job.run_id, RunStatus.COMPLETED, output
                )
        return OrchestratorResult(
            run_id=job.run_id, status=RunStatus.COMPLETED, final_output=output
        )

    tasks.run_workflow = scripted
    celery_app.worker_main(
        [
            "worker",
            "-Q",
            "workflows",
            "--pool=prefork",
            f"--concurrency={workers}",
            "--without-mingle",
            "--without-gossip",
            "--without-heartbeat",
            "--loglevel=WARNING",
        ]
    )


async def relay():
    from app.services.outbox import dispatch_pending

    while True:
        if not await dispatch_pending(limit=200):
            await asyncio.sleep(0.015)


def configure(root, database, broker):
    sys.path.insert(0, str(root))
    os.chdir(root)
    os.environ.update(
        PYTHONPATH=str(root),
        APP_ENV="test",
        DATABASE_POOL_SIZE="10",
        DATABASE_MAX_OVERFLOW="0",
        LOG_LEVEL="ERROR",
        DATABASE_URL=database.render_as_string(hide_password=False),
        REDIS_URL=broker,
        CELERY_BROKER_URL=broker,
        CELERY_RESULT_BACKEND=broker[:-1] + "1",
        OPENAI_API_KEY="",
        API_KEYS=secrets.token_hex(24),
        JWT_SECRET=secrets.token_hex(32),
        WEBHOOK_URL="",
        SLACK_WEBHOOK_URL="",
        PAGERDUTY_ROUTING_KEY="",
        OTEL_ENABLED="false",
        ENABLE_JUDGE="false",
        ENABLE_SEMANTIC_CACHE="false",
        ENABLE_SAFETY_CHECK="false",
        OUTBOX_PUBLISH_TIMEOUT_SECONDS="3600",
        WORKFLOW_CONFIG_PATH=str(root / "workflows.yml"),
    )


async def start(stack, folder, args, outbox):
    from app.db.models import Base
    from app.db.session import engine

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await engine.dispose()

    port = free_port()
    python = sys.executable
    script = str(Path(__file__).resolve())
    commands = {
        "api": [
            python,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            HOST,
            "--port",
            str(port),
            "--workers",
            str(args.api_workers),
            "--log-level",
            "warning",
            "--no-access-log",
        ],
        "worker": [python, script, "_worker", str(args.workers), str(folder)],
    }
    if outbox:
        commands["relay"] = [python, script, "_relay"]
    children = [
        (name, stack.enter_context(process(folder, name, cmd))) for name, cmd in commands.items()
    ]
    url = f"http://{HOST}:{port}"
    async with httpx.AsyncClient(base_url=url, trust_env=False, timeout=1) as client:
        for _ in range(400):
            check_children(children)
            if (folder / "ready").exists():
                try:
                    if (await client.get("/health")).status_code == 200:
                        return url, children
                except httpx.HTTPError:
                    pass
            await asyncio.sleep(0.10)
    raise RuntimeError("Services did not start")


def check_children(children):
    for name, proc in children:
        if proc.poll() is not None:
            raise RuntimeError(f"{name} exited with status {proc.returncode}")


def percentile(values, p):
    return round(sorted(values)[math.ceil(len(values) * p / 100) - 1], 3) if values else None


def latencies(values):
    return {f"p{p}_ms": percentile(values, p) for p in (50, 95, 99)}


def arrival_ns(origin, sequence, rate):
    """One global schedule. Each zero-based slot is independent of previous responses."""
    return origin + sequence * 1_000_000_000 // rate


async def wait_until(deadline, clock=time.monotonic_ns, sleep=asyncio.sleep):
    """Use absolute deadlines. Do not drop or reschedule slots after a slow response."""
    while (remaining := deadline - clock()) > 0:
        await sleep(remaining / 1e9)


def pacing_summary(rate, start_ns, requests, finish):
    """Use intended arrival times so a busy client pool cannot hide queued time."""
    slots = [arrival_ns(start_ns, i, rate) for i in range(len(requests))]
    if sorted(row.sequence for row in requests) != list(range(len(requests))):
        raise ValueError("An arrival slot is missing or repeated")
    starts = sorted(row.started_ns for row in requests)
    span = starts[-1] - start_ns
    response_span = max(row.finished_ns for row in requests) - start_ns
    # How many other due arrivals still await a client immediately after each start?
    backlog = max(bisect_right(slots, when) - count for count, when in enumerate(starts, 1))
    return {
        "target_jobs_per_s": rate,
        "planned_interval_ms": 1000 / rate,
        "observed_starts_per_s": (
            round((len(starts) - 1) * 1e9 / span, 3) if len(starts) > 1 and span > 0 else None
        ),
        "observed_responses_per_s": round(len(requests) * 1e9 / response_span, 3),
        "peak_waiting": backlog,
        "start_lag": latencies([(row.started_ns - slots[row.sequence]) / 1e6 for row in requests]),
        "scheduled_to_response": latencies(
            [(row.finished_ns - slots[row.sequence]) / 1e6 for row in requests]
        ),
        "scheduled_to_result": latencies(
            [
                (finish[row.run_id] - slots[row.sequence]) / 1e6
                for row in requests
                if row.run_id in finish
            ]
        ),
    }


async def drive(args, url, db, broker, children, outbox):
    requests, samples = [], []
    active = peak = 0
    remaining = iter(range(args.jobs))
    started = asyncio.Event()
    headers = {"X-API-Key": os.environ["API_KEYS"]}
    clients = [
        httpx.AsyncClient(base_url=url, headers=headers, trust_env=False, timeout=30)
        for _ in range(args.clients)
    ]

    async def submit(client):
        nonlocal active, peak
        await started.wait()
        for serial in remaining:
            if args.rate:
                await wait_until(arrival_ns(origin, serial, args.rate))
            body = {"input_type": "log", "raw_input": f"ERROR queue probe {serial}", "priority": 5}
            active += 1
            peak = max(active, peak)
            begin = time.time_ns()
            run_id = None
            try:
                response = await client.post("/workflows/submit", json=body)
                status = str(response.status_code)
                if response.status_code == 202:
                    run_id = response.json().get("run_id")
                    if not run_id:
                        status = "missing_id"
            except (httpx.HTTPError, ValueError) as exc:
                status = type(exc).__name__
            requests.append(Submission(serial, begin, time.time_ns(), status, run_id))
            active -= 1

    try:
        await asyncio.gather(*(c.get("/health") for c in clients))
        producers = asyncio.gather(*(submit(c) for c in clients))
        start_ns = time.time_ns()
        origin = time.monotonic_ns()
        started.set()
        previous, last_print, quiet = 0, 0, 0
        while True:
            check_children(children)
            status = dict(await db.fetch("select status, count(*) from workflow_runs group by 1"))
            pending = (
                await db.fetchval("select count(*) from workflow_outbox where state='pending'")
                if outbox
                else 0
            )
            pipe = broker.pipeline(transaction=False)
            for key in ["workflows", *[f"workflows\x06\x16{p}" for p in [3, 6, 9]]]:
                pipe.llen(key)
            *queues, in_flight = await pipe.hlen("unacked").execute()
            outstanding = sum(status.get(k, 0) for k in ("pending", "queued", "running"))
            elapsed = (time.time_ns() - start_ns) / 1e9
            batch = requests[previous:]
            previous = len(requests)
            sample = {
                "s": round(elapsed, 3),
                "responses": previous,
                "completed": status.get("completed", 0),
                "queued": status.get("queued", 0),
                "broker_depth": sum(queues),
                "pending_outbox": pending,
                "unacked": in_flight,
                "api_p95_ms": percentile([(x.finished_ns - x.started_ns) / 1e6 for x in batch], 95),
            }
            if args.rate:
                sample["started"] = previous + active
                sample["scheduled_to_response_p95_ms"] = percentile(
                    [
                        (row.finished_ns - arrival_ns(start_ns, row.sequence, args.rate)) / 1e6
                        for row in batch
                    ],
                    95,
                )
            samples.append(sample)
            if elapsed - last_print > 10:
                print(json.dumps(sample), flush=True)
                last_print = elapsed
            if producers.done():
                await producers
                quiet = quiet + 1 if not (outstanding or sum(queues) or in_flight or pending) else 0
                if (
                    quiet >= 2
                    or time.time_ns() - requests[-1].finished_ns > args.drain_timeout * 1e9
                ):
                    break
            await asyncio.sleep(0.25 if args.jobs < 5000 else 3)
    finally:
        await asyncio.gather(*(c.aclose() for c in clients))
    return start_ns, requests, samples, peak


def reconcile(*, jobs, start_ns, requests, peak, samples, records, starts, dispatch, rate=None):
    """Join the client, worker and database observations by the returned run ID."""
    accepted = {entry.run_id: entry for entry in requests if entry.status == "202" and entry.run_id}
    counters = Counter(row["status"] for row in records)
    completed = {row["id"]: row for row in records if row["status"] == "completed"}
    confirmed = completed.keys() & accepted.keys()
    arrival, pids = {}, set()
    for line in starts:
        run_id, timestamp, pid = line.split()
        arrival.setdefault(run_id, int(timestamp))
        pids.add(pid)
    finish = {key: int(completed[key]["updated_at"].timestamp() * 1e9) for key in confirmed}
    invalid = sum(
        completed[key]["final_output"] != f"error:{accepted[key].sequence}" for key in confirmed
    )
    responses = Counter(e.status for e in requests)
    submission_s = (requests[-1].finished_ns - start_ns) / 1e9
    elapsed_s = (max([requests[-1].finished_ns, *finish.values()]) - start_ns) / 1e9
    queue_wait = [
        (arrival[key] - accepted[key].started_ns) / 1e6 for key in accepted.keys() & arrival.keys()
    ]
    end_to_end = [(finish[key] - accepted[key].started_ns) / 1e6 for key in confirmed]
    summary = {
        "peak_in_flight": peak,
        "http": dict(responses),
        "accepted_unique": len(accepted),
        "statuses": dict(counters),
        "outbox_states": dispatch or {},
        "completed_accepted": len(confirmed),
        "missing_completions": len(accepted) - len(confirmed),
        "unexpected_runs": len({row["id"] for row in records} - accepted.keys()),
        "duplicate_run_ids": responses["202"] - len(accepted),
        "duplicate_executions": len(starts) - len(arrival),
        "executions": len(starts),
        "wrong_output": invalid,
        "peak_queued": max(x["queued"] for x in samples),
        "peak_broker_depth": max(x["broker_depth"] for x in samples),
        "api": latencies([(row.finished_ns - row.started_ns) / 1e6 for row in requests]),
        "submit_to_fixture_start": latencies(queue_wait),
        "submit_to_result": latencies(end_to_end),
        "submit_s": round(submission_s, 3),
        "total_s": round(elapsed_s, 3),
        "drain_s": round(elapsed_s - submission_s, 3),
        "accepted_per_s": round(len(accepted) / submission_s, 2),
        "completed_per_s": round(len(confirmed) / elapsed_s, 2),
    }
    if rate:
        summary["pacing"] = pacing_summary(rate, start_ns, requests, finish)
    summary["passed"] = (
        responses == {"202": jobs}
        and len(confirmed) == jobs
        and not invalid
        and len(starts) == len(arrival) == len(records) == jobs
        and arrival.keys() == accepted.keys()
        and not samples[-1]["unacked"]
        and not samples[-1]["broker_depth"]
        and (dispatch is None or dispatch == {"done": jobs})
    )
    return summary, len(pids)


async def measure(stack, folder, args, database, broker_url):
    source_hash = hashlib.sha256()
    for file in sorted((args.app / "app").rglob("*.py")):
        source_hash.update(file.relative_to(args.app).as_posix().encode())
        source_hash.update(file.read_bytes())
    outbox = (args.app / "app/services/outbox.py").is_file()
    url, children = await start(stack, folder, args, outbox)
    db = await asyncpg.connect(
        database.set(drivername="postgresql").render_as_string(hide_password=False)
    )
    broker = redis.asyncio.Redis.from_url(broker_url)
    try:
        start_ns, requests, samples, peak = await drive(args, url, db, broker, children, outbox)
        records = await db.fetch(
            "select id, status, final_output, created_at, updated_at from workflow_runs"
        )
        dispatch = None
        if outbox:
            dispatch = dict(
                await db.fetch("select state, count(*) from workflow_outbox group by 1")
            )
        versions = {
            "postgres": await db.fetchval("show server_version"),
            "redis": (await broker.info("server"))["redis_version"],
        }
    finally:
        await db.close()
        await broker.aclose()
    summary, workers = reconcile(
        jobs=args.jobs,
        start_ns=start_ns,
        requests=requests,
        peak=peak,
        samples=samples,
        records=records,
        starts=(folder / "starts").read_text().splitlines(),
        dispatch=dispatch,
        rate=args.rate,
    )
    import celery

    return {
        "setup": {
            "mode": "outbox" if outbox else "direct",
            "source_sha256": source_hash.hexdigest(),
            "jobs": args.jobs,
            "clients": args.clients,
            **({"rate": args.rate} if args.rate else {}),
            "workers": args.workers,
            "observed_workers": workers,
            "api_workers": args.api_workers,
            "python": platform.python_version(),
            "system": platform.system(),
            "machine": platform.machine(),
            "cpu_count": os.cpu_count(),
            "celery": celery.__version__,
            "redis_py": redis.__version__,
            **versions,
        },
        "summary": summary,
        "samples": samples,
    }


def compact(report):
    header = json.dumps({k: v for k, v in report.items() if k != "samples"}, indent=2)
    trace = ",\n".join("    " + json.dumps(sample) for sample in report["samples"])
    return header[:-2] + ',\n  "samples": [\n' + trace + "\n  ]\n}\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--app", type=Path, default=ROOT, help="Checkout to measure (default this repo)"
    )
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--api-workers", type=int, default=2)
    parser.add_argument("--clients", type=int, default=100)
    parser.add_argument("--jobs", type=int, default=1000)
    parser.add_argument(
        "--rate", type=int, help="Target aggregate arrivals per second. Omit to saturate clients."
    )
    parser.add_argument("--drain-timeout", type=int, default=1200)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.rate is not None and not 1 <= args.rate <= 1_000_000_000:
        parser.error("--rate must be a positive integer with at least 1 ns between arrivals")
    args.app, args.output = args.app.resolve(), args.output.resolve()
    if (
        not 1 <= args.clients <= args.jobs
        or min(args.workers, args.api_workers, args.drain_timeout) < 1
    ):
        parser.error("Pass positive counts and at least one job per client")
    sys.path.insert(0, str(ROOT))
    from benchmarks.reliability.postgres import postgres_url

    with TemporaryDirectory(prefix="workflow-scale-") as directory, postgres_url() as database:
        folder = Path(directory)
        with isolated_redis(folder) as broker, ExitStack() as stack:
            configure(args.app, database, broker)
            try:
                report = asyncio.run(measure(stack, folder, args, database, broker))
            except Exception:
                for file in folder.glob("*.log"):
                    tail = file.read_text(errors="replace")[-1800:]
                    for value in (
                        os.environ["API_KEYS"],
                        os.environ["JWT_SECRET"],
                        database.password,
                        broker.split(":")[2].split("@")[0],
                    ):
                        tail = tail.replace(value, "[redacted]")
                    print(file.name, tail, file=sys.stderr)
                raise
            args.output.write_text(compact(report))
            print(json.dumps(report["summary"], indent=2), flush=True)
            return int(not report["summary"]["passed"])


if __name__ == "__main__":
    if sys.argv[1:2] == ["_worker"]:
        worker(int(sys.argv[2]), Path(sys.argv[3]))
    elif sys.argv[1:2] == ["_relay"]:
        asyncio.run(relay())
    else:
        raise SystemExit(main())
