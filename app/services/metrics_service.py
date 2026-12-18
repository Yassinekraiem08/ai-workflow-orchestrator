"""Aggregate workflow metrics without returning requests or job metadata."""

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import extract, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import LLMTrace, ToolCall, WorkflowOutbox, WorkflowRun
from app.utils.enums import RunStatus
from app.utils.helpers import utcnow

WINDOW_SECONDS = 300


async def _queue_metrics(db: AsyncSession, now: datetime) -> tuple[dict[str, int], dict[str, Any]]:
    """Use the same time boundary for the outbox and recent run outcomes."""
    job = WorkflowOutbox
    active = (
        (
            await db.execute(
                select(
                    func.count().filter(job.state == "pending").label("pending"),
                    func.count().filter(job.state == "published").label("published"),
                    func.count().filter(job.state == "running").label("running"),
                    func.count()
                    .filter(job.state == "running", job.available_at <= now)
                    .label("expired_leases"),
                ).where(job.finished_at.is_(None))
            )
        )
        .mappings()
        .one()
    )

    run = WorkflowRun
    recent = run.updated_at.between(now - timedelta(seconds=WINDOW_SECONDS), now)
    completed = run.status == RunStatus.COMPLETED
    counts = select(
        run.status,
        func.count().label("total"),
        func.count().filter(recent).label("recent_count"),
    ).group_by(run.status)

    # PostgreSQL computes the nearest-rank percentile alongside the existing
    # lifetime totals. Only recent completions enter the ordered aggregate.
    postgres = db.get_bind().dialect.name == "postgresql"
    if postgres:
        duration_ms = extract("epoch", run.updated_at - run.created_at) * 1000
        counts = counts.add_columns(
            func.percentile_disc(0.95)
            .within_group(duration_ms)
            .filter(recent, completed)
            .label("p95_ms")
        )
    rows = (await db.execute(counts)).all()
    status_counts = {row.status: row.total for row in rows}
    recent_counts = {row.status: row.recent_count for row in rows}
    n = recent_counts.get(RunStatus.COMPLETED, 0)
    p95 = None
    if n and postgres:
        p95 = next(row.p95_ms for row in rows if row.status == RunStatus.COMPLETED)
    elif n:
        # SQLite lacks ordered-set aggregates. Sort only the timestamp pairs
        # in the window, preserving sub-millisecond precision in local tests.
        times = await db.execute(select(run.created_at, run.updated_at).where(recent, completed))
        durations = sorted((end - start).total_seconds() * 1000 for start, end in times)
        if durations:
            p95 = durations[(95 * len(durations) - 1) // 100]

    return status_counts, {
        **active,
        "depth": active["pending"] + active["published"],
        "window_seconds": WINDOW_SECONDS,
        "completed_runs": n,
        "failed_runs": recent_counts.get(RunStatus.FAILED, 0)
        + recent_counts.get(RunStatus.DEAD_LETTER, 0),
        "completions_per_minute": round(n * 60 / WINDOW_SECONDS, 3),
        "p95_completion_ms": round(float(p95), 3) if p95 is not None else None,
    }


async def get_metrics(db: AsyncSession) -> dict[str, Any]:
    status_counts, queue = await _queue_metrics(db, utcnow())
    total_runs = sum(status_counts.values())
    completed = status_counts.get(RunStatus.COMPLETED.value, 0)
    failed = status_counts.get(RunStatus.FAILED.value, 0)
    dead_letter = status_counts.get(RunStatus.DEAD_LETTER.value, 0)

    success_rate = (completed / total_runs) if total_runs > 0 else 0.0

    token_result = await db.execute(
        select(
            func.sum(LLMTrace.tokens_in).label("total_in"),
            func.sum(LLMTrace.tokens_out).label("total_out"),
            func.avg(LLMTrace.latency_ms).label("avg_latency"),
            func.sum(LLMTrace.estimated_cost_usd).label("total_cost"),
        )
    )
    token_row = token_result.one()

    tool_failures_result = await db.execute(
        select(ToolCall.tool_name, func.count(ToolCall.id).label("count"))
        .where(ToolCall.success.is_(False))
        .group_by(ToolCall.tool_name)
    )
    tool_failures = {row.tool_name: row.count for row in tool_failures_result}

    # Compute all three lifetime run aggregates in one pass.
    avg_quality, cache_hits, safety_violations = (
        await db.execute(
            select(
                func.avg(WorkflowRun.quality_score),
                func.count().filter(WorkflowRun.cache_hit),
                func.count().filter(WorkflowRun.safety_flagged),
            )
        )
    ).one()
    cache_hit_rate = round(cache_hits / total_runs, 4) if total_runs > 0 else 0.0

    return {
        "queue": queue,
        "total_runs": total_runs,
        "completed_runs": completed,
        "failed_runs": failed + dead_letter,
        "success_rate": round(success_rate, 4),
        "avg_latency_ms": round(float(token_row.avg_latency or 0), 2),
        "total_tokens_in": int(token_row.total_in or 0),
        "total_tokens_out": int(token_row.total_out or 0),
        "total_cost_usd": round(float(token_row.total_cost or 0.0), 6),
        "failure_breakdown": {
            "by_status": status_counts,
            "by_tool": tool_failures,
        },
        "avg_quality_score": round(float(avg_quality), 3) if avg_quality is not None else None,
        "cache_hit_rate": cache_hit_rate,
        "safety_violations": int(safety_violations),
    }
