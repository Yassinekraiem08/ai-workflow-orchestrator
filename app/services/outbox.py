"""Durable job handoff. Only a job ID crosses the broker boundary."""

from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import event, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db import session
from app.db.models import WorkflowOutbox as Job
from app.db.models import WorkflowRun
from app.utils.enums import RunStatus
from app.utils.helpers import utcnow


def enqueue(db: AsyncSession, run: WorkflowRun, action_id: str | None = None) -> None:
    """The caller commits the run and the job together, including review decisions."""
    now = utcnow()
    db.add(
        Job(
            job_id=uuid4().hex,
            # Let the ORM insert a new run in its final queued state before this job.
            run=run,
            priority=10 - run.priority,
            created_at=now,
            available_at=now,
            approved_action_id=action_id,
            skip_confidence_check=run.status == RunStatus.NEEDS_REVIEW and action_id is None,
        )
    )
    run.status = RunStatus.QUEUED
    run.updated_at = now


def _publish(job_id: str, priority: int) -> None:
    from app.workers.tasks import execute_workflow_task

    execute_workflow_task.apply_async(
        kwargs={"job_id": job_id}, task_id=job_id, priority=priority, retry=False
    )


async def dispatch_pending(
    session_factory=None, limit: int = 100, publish: Callable | None = None
) -> int:
    """Reserve a batch before I/O. Missing broker acknowledgments expire on the same deadline."""
    sessions = session_factory or session.AsyncSessionFactory
    publish = publish or _publish
    now = utcnow()
    async with sessions() as db:
        batch = list(
            await db.scalars(
                select(Job)
                .where(Job.finished_at.is_(None), Job.available_at <= now)
                .order_by(Job.available_at, Job.job_id)
                .limit(limit)
                .with_for_update(skip_locked=True)
            )
        )
        deliveries = []
        for job in batch:
            interrupted = job.state == "running"
            if interrupted or job.attempts >= settings.outbox_max_attempts:
                run = await db.get(WorkflowRun, job.run_id, with_for_update=True)
                # Never replay a potentially sent notification after a worker crash.
                if (
                    interrupted and job.approved_action_id
                ) or job.attempts >= settings.outbox_max_attempts:
                    job.state, job.finished_at, job.token = "dead", now, None
                    job.last_error = (
                        "Interrupted approved action"
                        if interrupted and job.approved_action_id
                        else "Dispatch budget exhausted"
                    )
                    run.status, run.updated_at = RunStatus.DEAD_LETTER, now
                    run.final_output = None
                    continue
                run.status, run.updated_at = RunStatus.QUEUED, now
                job.last_error = "Worker lease expired"
            job.attempts += 1
            job.state, job.token = "published", None
            job.available_at = now + timedelta(seconds=settings.outbox_publish_timeout_seconds)
            deliveries.append((job.job_id, job.priority, job.attempts))
        await db.commit()

    failures = []
    for job_id, priority, attempt in deliveries:
        try:
            publish(job_id=job_id, priority=priority)
        except Exception:
            failures.append((job_id, attempt))
    if failures:
        async with sessions() as db:
            for job_id, attempt in failures:
                # A lost ACK may already have allowed a worker to claim the job.
                await db.execute(
                    update(Job)
                    .where(Job.job_id == job_id, Job.state == "published", Job.attempts == attempt)
                    .values(
                        state="pending",
                        last_error="Broker publish failed",
                        available_at=utcnow()
                        + timedelta(seconds=min(60, 2 ** min(attempt - 1, 6))),
                    )
                )
            await db.commit()
    return len(batch)


class LostLease(Exception):
    """The job belongs to another worker or its execution window expired."""


@dataclass
class Lease:
    job_id: str
    token: str
    run_id: str
    done: bool = False

    def guard(self):
        return update(Job).where(
            Job.job_id == self.job_id,
            Job.token == self.token,
            Job.state == "running",
            Job.available_at > utcnow(),
        )


current: ContextVar[Lease | None] = ContextVar("current_job", default=None)


async def claim(db: AsyncSession, job_id: str):
    """Exactly one consumer can transition a published job to running."""
    now = utcnow()
    token = uuid4().hex
    job = (
        await db.scalars(
            update(Job)
            .where(Job.job_id == job_id, Job.state == "published", Job.available_at > now)
            .values(
                state="running",
                token=token,
                claimed_at=now,
                available_at=now + timedelta(seconds=settings.outbox_lease_seconds),
            )
            .returning(Job)
        )
    ).one_or_none()
    if job is None:
        return None
    run = await db.get(WorkflowRun, job.run_id, with_for_update=True)
    if run.status != RunStatus.QUEUED:
        job.state, job.finished_at, job.last_error = "dead", now, "Stale run"
        await db.commit()
        return None
    run.status, run.updated_at = RunStatus.RUNNING, now
    await db.commit()
    return Lease(job_id, token, job.run_id), job, run


def fence(db: AsyncSession) -> None:
    """Verify ownership in every transaction, including the pre-send reservation."""
    lease = current.get()
    if not lease:
        return

    @event.listens_for(db.sync_session, "before_commit")
    def protect(session):
        closing = session.info.pop("close_job", False)
        now = utcnow()
        values = (
            dict(state="done", finished_at=now, token=None)
            if closing
            else dict(available_at=now + timedelta(seconds=settings.outbox_lease_seconds))
        )
        if session.execute(lease.guard().values(**values)).rowcount != 1:
            raise LostLease()
        if closing:
            session.info["job_closed"] = True

    @event.listens_for(db.sync_session, "after_commit")
    def mark_done(session):
        if session.info.pop("job_closed", False):
            lease.done = True


async def finish(db: AsyncSession, lease: Lease, status: RunStatus, output: str | None) -> None:
    """Persist results from a runner that did not already finalize its job."""
    now = utcnow()
    if (
        await db.execute(lease.guard().values(state="done", finished_at=now, token=None))
    ).rowcount != 1:
        raise LostLease()
    await db.execute(
        update(WorkflowRun)
        .where(WorkflowRun.id == lease.run_id)
        .values(status=status, updated_at=now, final_output=output)
    )
    await db.commit()
