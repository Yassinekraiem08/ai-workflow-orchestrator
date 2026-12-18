import asyncio
import json

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_auth, require_owner
from app.core import state_manager
from app.db import session
from app.db.models import WorkflowRun
from app.db.schemas import WorkflowRunResponse, WorkflowStepResponse, WorkflowStepsResponse
from app.db.session import get_db
from app.services import workflow_service
from app.utils.enums import RunStatus
from app.utils.exceptions import WorkflowNotFoundError

router = APIRouter(prefix="/workflows", tags=["runs"], dependencies=[Depends(require_auth)])

_TERMINAL = {
    RunStatus.COMPLETED,
    RunStatus.FAILED,
    RunStatus.DEAD_LETTER,
    RunStatus.NEEDS_REVIEW,
    RunStatus.SAFETY_BLOCKED,
}


async def _owned_run(
    run_id: str,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(require_auth),
) -> WorkflowRun:
    try:
        run = await workflow_service.get_run(db, run_id)
    except WorkflowNotFoundError:
        raise HTTPException(status_code=404, detail=f"Workflow run '{run_id}' not found") from None
    require_owner(run, user_id)
    return run


@router.get("/review-queue", response_model=list[WorkflowRunResponse])
async def get_review_queue(
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(require_auth),
) -> list[WorkflowRunResponse]:
    """
    Returns this caller's workflow runs awaiting human review (needs_review status),
    ordered by priority then submission time.
    """
    runs = await workflow_service.get_review_queue(db, user_id)
    return [WorkflowRunResponse.from_orm_run(r) for r in runs]


@router.get("/{run_id}", response_model=WorkflowRunResponse)
async def get_workflow(
    run: WorkflowRun = Depends(_owned_run),
) -> WorkflowRunResponse:
    # Redis progress can lag a review transition. Reads must never undo a decision.
    return WorkflowRunResponse.from_orm_run(run)


@router.get("/{run_id}/steps", response_model=WorkflowStepsResponse)
async def get_workflow_steps(
    run: WorkflowRun = Depends(_owned_run),
    db: AsyncSession = Depends(get_db),
) -> WorkflowStepsResponse:
    steps = await workflow_service.get_steps(db, run.id)
    return WorkflowStepsResponse(
        run_id=run.id,
        steps=[WorkflowStepResponse.from_orm_step(s) for s in steps],
    )


@router.get("/{run_id}/stream")
async def stream_workflow(run: WorkflowRun = Depends(_owned_run)) -> StreamingResponse:
    """
    Server-Sent Events stream for live workflow progress.

    Events emitted:
      - connected      — immediately on connect, confirms access to the run
      - step_completed — each time a new step finishes (includes step summary)
      - status_changed — when run status transitions (running → completed, etc.)
      - done           — terminal event; stream closes after this

    Usage:
      curl -N -H "Authorization: Bearer <token>" \\
           http://localhost:8000/workflows/{run_id}/stream
    """
    run_id, owner = run.id, run.user_id

    async def event_generator():
        yield _sse("connected", {"run_id": run_id})

        last_step_count = 0
        last_status: RunStatus | None = None
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 300
        while loop.time() < deadline:
            # A crashed worker cannot write terminal state to Redis. Read the
            # durable status using a short session, never held over a yield.
            async with session.AsyncSessionFactory() as db:
                value = await db.scalar(
                    select(WorkflowRun.status).where(
                        WorkflowRun.id == run_id, WorkflowRun.user_id == owner
                    )
                )
            if value is None:
                yield _sse("done", {"status": "unavailable"})
                return
            status = RunStatus(value)
            try:
                async with asyncio.timeout(1):
                    context = await state_manager.get_context(run_id)
            except (RedisError, OSError):
                context = {}

            # Push any newly completed steps
            completed_steps = context.get("completed_steps", [])
            if len(completed_steps) > last_step_count:
                for step in completed_steps[last_step_count:]:
                    yield _sse("step_completed", step)
                last_step_count = len(completed_steps)

            # Push status change
            if status != last_status:
                yield _sse("status_changed", {"status": status.value})
                last_status = status

                if status in _TERMINAL:
                    yield _sse("done", {"status": status.value})
                    return
            await asyncio.sleep(1)

        # Timed out
        yield _sse("done", {"status": "timeout", "message": "Stream exceeded 5-minute limit"})

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"
