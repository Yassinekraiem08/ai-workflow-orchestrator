"""Replay 100 notifications 100 times each in a new, private PostgreSQL cluster."""

import argparse
import asyncio
import json
import platform
from collections import Counter
from functools import partial
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

import httpx
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core import executor
from app.db.models import ToolCall
from app.services import workflow_service
from benchmarks.reliability.postgres import temporary_postgres
from benchmarks.reliability.profiles import TOOLS, arguments, offline_tools, receipt

PROFILES = ("post", "slack", "trigger", "acknowledge", "resolve")
FANOUT = 20
ROUNDS = 5
FAULTS = ("accepted", "accepted", "rejected", "unknown")


async def replay_key(sessions, index, counts):
    profile = PROFILES[index % len(PROFILES)]
    outcome = FAULTS[index % len(FAULTS)]
    run_id, incident = f"run_{index}", f"INC-{index}"
    tool, args = TOOLS[profile], arguments(profile, incident)
    async with sessions() as db:
        await workflow_service.create_run(db, run_id, "log", incident, 1)
        step = await workflow_service.create_step(db, run_id, "notify", 1)
        replay = await workflow_service.create_step(db, run_id, "replanned", 2)

    entered, release = asyncio.Event(), asyncio.Event()
    sends = 0

    async def receive(request):
        nonlocal sends
        sends += 1
        if sends == 1:
            entered.set()
            await release.wait()
        if outcome == "unknown":
            raise httpx.ReadTimeout("Lost acknowledgement", request=request)
        if outcome == "rejected":
            return httpx.Response(503)
        return receipt(profile)

    async def dispatch(step_id):
        async with sessions() as db:
            return await executor._execute_tool_with_retries(
                db, run_id, step_id, tool, args, executor.logger
            )

    async def burst(phase, expected):
        responses = await asyncio.gather(*(dispatch(replay.id) for _ in range(FANOUT)))
        counts[f"{phase}_replays"] += len(responses)
        for result in responses:
            output = result["output"]
            if (
                output.get("duplicate") is True
                and output.get("delivery") == expected
                and result["success"] == (expected == "accepted")
            ):
                counts[f"{phase}_correct"] += 1

    client = partial(httpx.AsyncClient, transport=httpx.MockTransport(receive))
    with patch.object(httpx, "AsyncClient", client):
        original = asyncio.create_task(dispatch(step.id))
        try:
            # The claim was committed but no receipt exists yet.
            await entered.wait()
            await burst("in_flight", "unknown")
        finally:
            release.set()
            response = await original
        for _ in range(ROUNDS - 1):
            await burst("settled", outcome)

    counts["originals"] += 1
    counts["mock_http_requests"] += sends
    counts["duplicate_sends"] += max(0, sends - 1)
    if response["output"].get("delivery") != outcome or response["success"] != (
        outcome == "accepted"
    ):
        counts["incorrect_originals"] += 1
    async with sessions() as db:
        rows = (await db.scalars(select(ToolCall).where(ToolCall.run_id == run_id))).all()
        counts["receipts"] += len(rows)
        if len(rows) != 1 or rows[0].result["delivery"] != outcome or rows[0].step_id != step.id:
            counts["incorrect_receipts"] += 1


async def run():
    counts = Counter(duplicate_sends=0, incorrect_originals=0, incorrect_receipts=0)
    groups = {outcome: Counter() for outcome in sorted(set(FAULTS))}
    with offline_tools():
        async with temporary_postgres(pool_size=FANOUT) as engine:
            sessions = async_sessionmaker(engine, expire_on_commit=False)
            async with engine.connect() as db:
                version = await db.scalar(text("SHOW server_version"))

            # Hold each connection until every session has checked out a distinct backend.
            barrier = asyncio.Barrier(FANOUT)

            async def backend_pid():
                async with sessions() as db:
                    pid = await db.scalar(text("SELECT pg_backend_pid()"))
                    await barrier.wait()
                    return pid

            async with asyncio.timeout(30):
                pids = set(await asyncio.gather(*(backend_pid() for _ in range(FANOUT))))
            start = perf_counter()
            for index in range(100):
                async with asyncio.timeout(30):
                    await replay_key(sessions, index, groups[FAULTS[index % len(FAULTS)]])
            elapsed = perf_counter() - start
    for group in groups.values():
        counts.update(group)
    counts["replays"] = counts["in_flight_replays"] + counts["settled_replays"]
    counts["correct_suppressions"] = counts["in_flight_correct"] + counts["settled_correct"]
    passed = (
        counts["correct_suppressions"] == counts["replays"] == 10_000
        and counts["mock_http_requests"] == counts["originals"] == counts["receipts"] == 100
        and counts["duplicate_sends"]
        == counts["incorrect_originals"]
        == counts["incorrect_receipts"]
        == 0
        and len(pids) == FANOUT
    )
    return {
        "suite": "postgres-replay-v1",
        "passed": passed,
        "postgres": version,
        "python": platform.python_version(),
        "transport": "httpx.MockTransport",
        "backend_pids_at_warmup": len(pids),
        "replays_per_burst": FANOUT,
        "bursts_per_key": ROUNDS,
        "elapsed_seconds": round(elapsed, 3),
        "summary": counts,
        "by_original_outcome": groups,
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--save", action="store_true", help="Replace replay.json")
    args = cli.parse_args()
    report = asyncio.run(run())
    output = json.dumps(report, indent=2) + "\n"
    if args.save:
        Path(__file__).with_name("replay.json").write_text(output)
    print(output, end="")
    raise SystemExit(int(not report["passed"]))
