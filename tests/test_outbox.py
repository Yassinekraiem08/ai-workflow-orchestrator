"""Exercise the production publisher, lease and API transaction boundaries."""

import asyncio
import os
from datetime import timedelta
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException
from sqlalchemy import event, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import routes_workflows as api
from app.config import settings
from app.core.orchestrator import ActionReview, OrchestratorResult
from app.db.models import Base, WorkflowRun
from app.db.models import WorkflowOutbox as Job
from app.db.schemas import WorkflowSubmitRequest
from app.services import outbox, workflow_service
from app.utils.enums import RunStatus
from app.utils.helpers import utcnow
from app.workers.tasks import run_job

REQUEST = WorkflowSubmitRequest(input_type="log", raw_input="Example event")


@pytest.fixture
async def sessions():
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as db:
        await db.run_sync(Base.metadata.create_all)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    finally:
        await engine.dispose()


async def submit(sessions):
    async with sessions() as db:
        run = await api.submit_workflow(REQUEST, db, "owner", None)
        return run.run_id


async def expire(sessions, job_id):
    async with sessions.begin() as db:
        await db.execute(
            update(Job)
            .where(Job.job_id == job_id)
            .values(available_at=utcnow() - timedelta(seconds=1))
        )


async def publish(sessions):
    send = Mock()
    assert await outbox.dispatch_pending(sessions, publish=send) == 1
    send.assert_called_once()
    return send.call_args.kwargs["job_id"]


async def check_submission_boundary(sessions):
    """Check the write sequence and a rollback after the first real insert."""
    writes = []

    def record(conn, cursor, sql, params, context, many):
        if context.isinsert or context.isupdate or context.isdelete:
            writes.append((sql.split()[0].upper(), context.compiled.statement.table.name))

    def reject(mapper, connection, job):
        # This lookup sees the run inside the current, still uncommitted transaction.
        assert (
            connection.scalar(select(WorkflowRun.status).where(WorkflowRun.id == job.run_id))
            == RunStatus.QUEUED
        )
        raise RuntimeError("failed outbox insert")

    event.listen(Job, "before_insert", reject)
    try:
        with pytest.raises(RuntimeError, match="outbox insert"):
            await submit(sessions)
    finally:
        event.remove(Job, "before_insert", reject)
    async with sessions() as db:
        assert await db.scalar(select(WorkflowRun)) is None
        assert await db.scalar(select(Job)) is None

    engine = sessions.kw["bind"].sync_engine
    event.listen(engine, "before_cursor_execute", record)
    try:
        run_id = await submit(sessions)
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert writes == [("INSERT", "workflow_runs"), ("INSERT", "workflow_outbox")]
    async with sessions() as db:
        run = await db.get(WorkflowRun, run_id)
        job = (await db.scalars(select(Job))).one()
        assert run.user_id == "owner" and run.status == RunStatus.QUEUED
        assert job.run_id == run.id and job.state == "pending"
        assert job.priority == 10 - run.priority


async def test_submission_is_atomic_and_requires_only_two_inserts(sessions):
    await check_submission_boundary(sessions)


async def test_request_key_is_never_queued(sessions):
    with pytest.raises(HTTPException) as exc:
        async with sessions() as db:
            await api.submit_workflow(REQUEST, db, "owner", "fake-provider-key")
    assert exc.value.status_code == 400
    async with sessions() as db:
        assert await db.scalar(select(Job)) is None
        assert await db.scalar(select(WorkflowRun)) is None


async def test_publish_error_and_lost_message_exhaust_budget_then_manual_retry(
    sessions, monkeypatch
):
    monkeypatch.setattr(settings, "outbox_max_attempts", 2)
    run_id = await submit(sessions)
    broker = Mock(side_effect=ConnectionError("unsafe broker details"))
    await outbox.dispatch_pending(sessions, publish=broker)
    job_id = broker.call_args.kwargs["job_id"]
    async with sessions() as db:
        job = await db.get(Job, job_id)
        assert job.state == "pending" and job.attempts == 1
        assert job.last_error == "Broker publish failed"
    assert await outbox.dispatch_pending(sessions, publish=broker) == 0
    await expire(sessions, job_id)
    assert await publish(sessions) == job_id
    # Simulate a broker that accepted the job and lost it before worker delivery.
    await expire(sessions, job_id)
    assert await outbox.dispatch_pending(sessions, publish=broker) == 1
    broker.assert_called_once()
    async with sessions() as db:
        assert (await db.get(WorkflowRun, run_id)).status == RunStatus.DEAD_LETTER
        assert (await db.get(Job, job_id)).state == "dead"
        assert (await api.retry_workflow(run_id, db, "owner", None)).status == RunStatus.QUEUED
    new_id = await publish(sessions)
    assert new_id != job_id
    runner = AsyncMock(return_value=OrchestratorResult(run_id=run_id, status=RunStatus.COMPLETED))
    assert (await run_job(job_id, runner, sessions))["status"] == "ignored"
    assert (await run_job(new_id, runner, sessions))["status"] == RunStatus.COMPLETED
    assert (await run_job(new_id, runner, sessions))["status"] == "ignored"
    runner.assert_awaited_once()


async def test_approved_job_interruption_requires_reconciliation(sessions):
    run_id = await submit(sessions)
    original = await publish(sessions)
    review = ActionReview(
        action_id="b" * 64,
        step_id="s",
        tool_name="webhook",
        remaining=[],
        completed=[],
        replan_count=0,
    )
    result = OrchestratorResult(
        run_id=run_id, status=RunStatus.NEEDS_REVIEW, final_output=review.model_dump_json()
    )
    await run_job(original, AsyncMock(return_value=result), sessions)
    async with sessions() as db:
        await api.approve_workflow(
            run_id, api.Approval(action_id=review.action_id), db, "owner", None
        )
    approved = await publish(sessions)
    runner = AsyncMock(side_effect=RuntimeError("worker interrupted"))
    assert (await run_job(approved, runner, sessions))["status"] == "interrupted"
    await expire(sessions, approved)
    send = Mock()
    assert await outbox.dispatch_pending(sessions, publish=send) == 1
    send.assert_not_called()
    assert (await run_job(approved, runner, sessions))["status"] == "ignored"
    async with sessions() as db:
        assert (await db.get(WorkflowRun, run_id)).status == "dead_letter"
        assert (await db.get(Job, approved)).last_error == "Interrupted approved action"


async def check_worker_fence(sessions):
    run_id = await submit(sessions)
    job_id = await publish(sessions)
    async with sessions() as db:
        lease, _, _ = await outbox.claim(db, job_id)
    async with sessions() as db:
        assert await outbox.claim(db, job_id) is None
    await expire(sessions, job_id)
    assert await publish(sessions) == job_id
    async with sessions() as db:
        second, _, _ = await outbox.claim(db, job_id)
    assert lease.token != second.token
    context = outbox.current.set(lease)
    try:
        async with sessions() as db:
            outbox.fence(db)
            with pytest.raises(outbox.LostLease):
                await workflow_service.update_run_status(db, run_id, RunStatus.FAILED)
        async with sessions() as db:
            with pytest.raises(outbox.LostLease):
                await outbox.finish(db, lease, RunStatus.FAILED, "old")
    finally:
        outbox.current.reset(context)
    async with sessions() as db:
        await outbox.finish(db, second, RunStatus.COMPLETED, "new")
    async with sessions() as db:
        run = await db.get(WorkflowRun, run_id)
        assert run.status == "completed" and run.final_output == "new"
        job = await db.get(Job, job_id)
        assert job.state == "done" and job.attempts == 2


async def test_expired_worker_cannot_overwrite_replacement(sessions):
    await check_worker_fence(sessions)


@pytest.mark.skipif(
    os.getenv("RUN_POSTGRES_TESTS") != "1", reason="Starts an isolated PostgreSQL cluster"
)
async def test_postgres_recovery_and_concurrent_publishers():
    pytest.importorskip("pgserver")
    from benchmarks.reliability.postgres import temporary_postgres

    async with temporary_postgres() as engine:
        sessions = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
        await check_worker_fence(sessions)
        for _ in range(6):
            await submit(sessions)
        send = Mock()
        batches = await asyncio.gather(
            *(outbox.dispatch_pending(sessions, limit=3, publish=send) for _ in range(3))
        )
        assert sum(batches) == send.call_count == 6
        assert len({call.kwargs["job_id"] for call in send.call_args_list}) == 6


@pytest.mark.skipif(
    os.getenv("RUN_POSTGRES_TESTS") != "1", reason="Starts an isolated PostgreSQL cluster"
)
async def test_postgres_submission_is_atomic_and_requires_only_two_inserts():
    pytest.importorskip("pgserver")
    from benchmarks.reliability.postgres import temporary_postgres

    async with temporary_postgres() as engine:
        sessions = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
        await check_submission_boundary(sessions)
