"""Run four isolated failure drills. See README.md for evidence and non-goals."""

import argparse
import asyncio
import json
import os
import signal
import subprocess
import sys
from collections import Counter
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
from sqlalchemy import select

from benchmarks.reliability.postgres import temporary_postgres
from load_tests.scale import isolated_redis

CUTS = ("before", "after", "worker", "receiver")


def child(mode, expected_tasks=1):
    result = subprocess.run(
        [sys.executable, "-m", "benchmarks.crash.child", mode, str(expected_tasks)],
        capture_output=True,
        timeout=30,
        text=True,
    )
    expected = -signal.SIGKILL if mode.startswith("crash-") else 0
    if result.returncode != expected:
        raise RuntimeError(
            f"{mode}: exit {result.returncode}, expected {expected}\n{result.stderr[-1200:]}"
        )


async def inspect_run(engine, run_id):
    from app.db.models import WorkflowOutbox, WorkflowRun

    query = (
        select(
            WorkflowOutbox.state,
            WorkflowOutbox.available_at,
            WorkflowRun.status,
            WorkflowRun.final_output,
            WorkflowOutbox.attempts,
        )
        .join(WorkflowRun, WorkflowRun.id == WorkflowOutbox.run_id)
        .where(WorkflowRun.id == run_id)
        .order_by(WorkflowOutbox.created_at.desc())
        .limit(1)
    )
    async with engine.connect() as conn:
        return (await conn.execute(query)).one()


async def drill(cut, client, engine, events):
    from app.db.models import ToolCall

    events.write_text("")
    incident = "notify" if cut == "receiver" else "log"
    response = await client.post(
        "/workflows/submit", json={"input_type": "log", "raw_input": incident}
    )
    assert response.status_code == 202, response.text
    run_id = response.json()["run_id"]
    assert (await inspect_run(engine, run_id)).state == "pending"

    async def approve():
        child("publish")
        child("worker")
        review = await inspect_run(engine, run_id)
        assert (review.state, review.status) == ("done", "needs_review"), review
        decision = {"action_id": json.loads(review.final_output)["action_id"]}
        result = await client.post(f"/workflows/{run_id}/approve", json=decision)
        assert result.status_code == 202, result.text

    if cut == "receiver":
        await approve()
    if cut in ("worker", "receiver"):
        child("publish")
    child("crash-" + cut)
    interrupted = await inspect_run(engine, run_id)
    assert interrupted.state == ("published" if cut in ("before", "after") else "running")
    assert interrupted.status == ("queued" if cut in ("before", "after") else "running")
    assert (
        events.read_text().splitlines()[-1]
        == {
            "before": "publishing",
            "after": "published",
            "worker": "classified",
            "receiver": "receiver",
        }[cut]
    )
    # Wait for real lease expiry. Never change timestamps to force recovery.
    remaining = (interrupted.available_at - datetime.now(UTC)).total_seconds()
    await asyncio.sleep(max(0.0, remaining) + 0.05)
    child("publish")

    if cut == "receiver":
        stopped = await inspect_run(engine, run_id)
        assert (stopped.state, stopped.status) == ("dead", "dead_letter"), stopped
        # Even a new retry and an explicit second approval must not duplicate the send.
        retry = await client.post(f"/workflows/{run_id}/retry")
        assert retry.status_code == 202, retry.text
        await approve()
        child("publish")
    child("worker", expected_tasks=2 if cut == "after" else 1)
    final = await inspect_run(engine, run_id)
    counts = Counter(events.read_text().splitlines())
    async with engine.connect() as conn:
        calls = (
            await conn.execute(
                select(ToolCall.success, ToolCall.result).where(ToolCall.run_id == run_id)
            )
        ).all()
    assert len(calls) == 1, calls
    assert final.state == "done", final
    result = {
        "cut": cut,
        "status_after_kill": interrupted.status,
        "final_run_status": final.status,
        "observed_events": dict(counts),
        "tool_records": len(calls),
    }
    if cut == "receiver":
        assert final.status == "failed" and counts["receiver"] == 1, result
        assert counts["returned_needs_review"] == 2
        steps = await client.get(f"/workflows/{run_id}/steps")
        steps.raise_for_status()
        duplicate = [
            step["output_data"]["tool_result"]["output"]
            for step in steps.json()["steps"]
            if step["status"] == "failed"
        ]
        assert duplicate == [{"delivery": "unknown", "duplicate": True}], duplicate
        result["retry_duplicate_suppressed"] = True
        assert not calls[0].success and calls[0].result["delivery"] == "unknown", calls
        result.update(
            automatic_recovery_status=stopped.status, delivery=calls[0].result["delivery"]
        )
    else:
        assert final.status == "completed" and final.attempts == 2 and calls[0].success, result
        assert counts["received"] == counts["published"] == (1 if cut == "before" else 2), result
        assert counts["returned_completed"] == 1
        assert counts["classified"] == (2 if cut == "worker" else 1), result
        assert counts["returned_ignored"] == int(cut == "after"), result
    return result


async def run(cuts):
    with (
        TemporaryDirectory(prefix="workflow-crash-") as folder,
        isolated_redis(Path(folder)) as url,
    ):
        events = Path(folder) / "events"
        async with temporary_postgres() as engine:
            env = {
                "DATABASE_URL": engine.url.render_as_string(hide_password=False),
                "REDIS_URL": url,
                "CELERY_BROKER_URL": url,
                "CELERY_RESULT_BACKEND": url,
                "APP_ENV": "test",
                "LOG_LEVEL": "WARNING",
                "API_KEYS": "crash-fixture",
                "OPENAI_API_KEY": "",
                "OTEL_ENABLED": "false",
                "ENABLE_SAFETY_CHECK": "false",
                "ENABLE_SEMANTIC_CACHE": "false",
                "ENABLE_JUDGE": "false",
                "WEBHOOK_URL": "https://example.invalid/events",
                "CRASH_PARENT": str(os.getpid()),
                "CRASH_EVENTS": str(events),
                "OUTBOX_MAX_ATTEMPTS": "5",
                "CONFIDENCE_THRESHOLD": "0.65",
                "OUTBOX_LEASE_SECONDS": "2",
                "OUTBOX_PUBLISH_TIMEOUT_SECONDS": "5",
            }
            with patch.dict(os.environ, env):
                from app.db import session
                from app.main import app

                assert session.engine.url == engine.url
                try:
                    async with httpx.AsyncClient(
                        transport=httpx.ASGITransport(app=app),
                        base_url="http://fixture",
                        headers={"X-API-Key": env["API_KEYS"]},
                    ) as client:
                        return [await drill(cut, client, engine, events) for cut in cuts]
                finally:
                    await session.engine.dispose()


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run without -O to enable evidence checks.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", choices=CUTS)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    rows = asyncio.run(run([args.only] if args.only else CUTS))
    report = (
        json.dumps(
            {
                "versions": {
                    name: version(name)
                    for name in ("celery", "kombu", "redis", "redislite", "pgserver")
                },
                "worker_pool": "solo",
                "transport": "httpx.MockTransport",
                "completed_checks": len(rows),
                "checks": rows,
            },
            indent=2,
        )
        + "\n"
    )
    print(report, end="")
    if args.output:
        args.output.write_text(report)
