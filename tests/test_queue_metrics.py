"""Observe the outbox and workflow snapshots through the metrics response."""

import os
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.api.routes_health import get_metrics
from app.db.models import Base, WorkflowOutbox, WorkflowRun
from app.services import metrics_service
from app.utils.enums import RunStatus

NOW = datetime(2026, 1, 3, 12, tzinfo=UTC)


@pytest.fixture
async def db(monkeypatch):
    monkeypatch.setattr(metrics_service, "utcnow", lambda: NOW)
    engine = create_async_engine("sqlite+aiosqlite://")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with AsyncSession(engine) as session:
            yield session
    finally:
        await engine.dispose()


def run(name, status, age=0, latency_ms=100):
    end = NOW - timedelta(seconds=age)
    return WorkflowRun(
        id=name,
        input_type="log",
        raw_input="private contents",
        user_id="private owner",
        status=status,
        created_at=end - timedelta(milliseconds=latency_ms),
        updated_at=end,
    )


async def test_empty_queue_has_no_observed_latency(db):
    result = await get_metrics(db)
    assert result.queue.model_dump() == {
        "depth": 0,
        "pending": 0,
        "published": 0,
        "running": 0,
        "expired_leases": 0,
        "window_seconds": 300,
        "completed_runs": 0,
        "failed_runs": 0,
        "completions_per_minute": 0.0,
        "p95_completion_ms": None,
    }


async def test_depth_excludes_running_finished_and_review_jobs(db):
    for i, (state, delay, status) in enumerate(
        [
            ("pending", 5, RunStatus.QUEUED),
            ("pending", -1, RunStatus.QUEUED),
            ("published", 15, RunStatus.QUEUED),
            ("running", 30, RunStatus.RUNNING),
            ("running", 0, RunStatus.RUNNING),
            ("done", -1, RunStatus.NEEDS_REVIEW),
            ("dead", -1, RunStatus.DEAD_LETTER),
        ]
    ):
        name = f"private-run-{i}"
        db.add(run(name, status))
        await db.flush()
        db.add(
            WorkflowOutbox(
                run_id=name,
                job_id=f"private-job-{i}",
                state=state,
                priority=4,
                created_at=NOW - timedelta(minutes=2),
                available_at=NOW + timedelta(seconds=delay),
                finished_at=NOW if state in ("done", "dead") else None,
                last_error="private error",
                token="private token",
                approved_action_id="private action",
            )
        )
    await db.commit()
    result = await get_metrics(db)
    assert result.queue.depth == 3
    assert result.queue.pending == 2
    assert result.queue.published == 1
    assert result.queue.running == 2
    assert result.queue.expired_leases == 1
    assert result.queue.failed_runs == 1
    assert result.failure_breakdown.by_status == {
        "queued": 3,
        "running": 2,
        "needs_review": 1,
        "dead_letter": 1,
    }
    assert "private" not in result.model_dump_json()


async def check_recent_runs(db):
    # One completion at the cutoff started before it. Keep the entire latency.
    db.add_all([run(str(i), RunStatus.COMPLETED, age=300, latency_ms=i) for i in range(1, 21)])
    db.add_all(
        [
            run("old", RunStatus.COMPLETED, age=301, latency_ms=1000),
            run("future", RunStatus.COMPLETED, age=-1, latency_ms=1000),
            run("failed", RunStatus.FAILED),
            run("dead", RunStatus.DEAD_LETTER, age=300),
            run("old_dead", RunStatus.DEAD_LETTER, age=301),
            run("review", RunStatus.NEEDS_REVIEW),
            run("paused", RunStatus.SAFETY_BLOCKED),
        ]
    )
    await db.commit()
    result = await get_metrics(db)
    assert result.completed_runs == 22
    assert result.failed_runs == 3
    assert result.queue.completed_runs == 20
    assert result.queue.failed_runs == 2
    assert result.queue.completions_per_minute == 4.0
    assert result.queue.p95_completion_ms == 19.0
    assert result.avg_latency_ms == 0.0


async def test_recent_runs_sqlite(db):
    await check_recent_runs(db)


async def test_recent_runs_postgres(monkeypatch):
    if os.getenv("RUN_POSTGRES_TESTS") != "1":
        pytest.skip("Set RUN_POSTGRES_TESTS=1 to start temporary PostgreSQL")
    pytest.importorskip("pgserver")
    from benchmarks.reliability.postgres import temporary_postgres

    monkeypatch.setattr(metrics_service, "utcnow", lambda: NOW)
    async with temporary_postgres() as engine, AsyncSession(engine) as session:
        await check_recent_runs(session)
