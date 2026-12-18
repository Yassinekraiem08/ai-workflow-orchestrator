import asyncio
from contextvars import Context

from celery.signals import worker_process_shutdown

from app.core.orchestrator import OrchestratorInput, run_workflow
from app.db import session
from app.services import outbox
from app.services.logging_service import get_logger
from app.workers.celery_app import celery_app

logger = get_logger(__name__)
_runner: asyncio.Runner | None = None


async def run_job(job_id: str, runner=None, session_factory=None) -> dict:
    sessions = session_factory or session.AsyncSessionFactory
    async with sessions() as db:
        claimed = await outbox.claim(db, job_id)
    if not claimed:
        return {"status": "ignored"}
    lease, job, run = claimed
    context = outbox.current.set(lease)
    try:
        result = await (runner or run_workflow)(
            OrchestratorInput(
                run_id=run.id,
                input_type=run.input_type,
                raw_input=run.raw_input,
                priority=run.priority,
                skip_confidence_check=job.skip_confidence_check,
                approved_action_id=job.approved_action_id,
            )
        )
        if not lease.done:
            async with sessions() as db:
                await outbox.finish(db, lease, result.status, result.final_output)
        return result.model_dump()
    except outbox.LostLease:
        return {"status": "ignored"}
    except Exception as exc:
        # Leave the lease intact. The dispatcher owns bounded crash recovery.
        logger.error("worker_interrupted", job_id=job_id, reason=type(exc).__name__)
        return {"status": "interrupted"}
    finally:
        outbox.current.reset(context)


@celery_app.task(
    name="app.workers.tasks.execute_workflow_task", queue="workflows", ignore_result=True
)
def execute_workflow_task(job_id: str) -> dict:
    """Each prefork child owns a single loop. Keep workflow content off the result backend."""
    global _runner
    if _runner is None:
        _runner = asyncio.Runner()
    result = _runner.run(run_job(job_id), context=Context())
    return {"job_id": job_id, "status": result["status"]}


@worker_process_shutdown.connect
def close_loop(**kwargs):
    global _runner
    if _runner:
        _runner.run(session.engine.dispose())
        _runner.close()
        _runner = None
