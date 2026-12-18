from fastapi import APIRouter, Depends, Header, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_auth, require_owner
from app.core.orchestrator import ActionReview
from app.db.models import WorkflowRun
from app.db.schemas import WorkflowRunResponse, WorkflowSubmitRequest
from app.db.session import get_db
from app.services import workflow_service
from app.services.prometheus_service import WORKFLOW_SUBMISSIONS
from app.utils.enums import RunStatus
from app.utils.exceptions import WorkflowNotFoundError
from app.utils.helpers import generate_run_id, utcnow
from app.workers.tasks import execute_workflow_task

router = APIRouter(prefix="/workflows", tags=["workflows"], dependencies=[Depends(require_auth)])


async def _owned_for_update(db: AsyncSession, run_id: str, user_id: str) -> WorkflowRun:
    try:
        run = await workflow_service.get_run(db, run_id)
    except WorkflowNotFoundError:
        raise HTTPException(status_code=404, detail=f"Workflow run '{run_id}' not found") from None
    require_owner(run, user_id)
    # Serialize review and retry decisions for this run.
    await db.refresh(run, with_for_update=True)
    return run


async def _enqueue(
    db: AsyncSession, run: WorkflowRun, api_key: str | None, *, review: ActionReview | None = None
) -> WorkflowRunResponse:
    approving = run.status == RunStatus.NEEDS_REVIEW
    # Commit before publishing. A fast worker may reach its next review immediately.
    run.status = RunStatus.QUEUED
    run.updated_at = utcnow()
    await db.commit()
    try:
        execute_workflow_task.apply_async(
            kwargs={
                "run_id": run.id,
                "input_type": run.input_type,
                "raw_input": run.raw_input,
                "priority": run.priority,
                "skip_confidence_check": approving and review is None,
                "approved_action_id": review.action_id if review else None,
                "openai_api_key": api_key,
            },
            priority=10 - run.priority,
        )
    except Exception:
        await db.refresh(run, with_for_update=True)
        if run.status == RunStatus.QUEUED:
            run.status = RunStatus.NEEDS_REVIEW if approving else RunStatus.FAILED
            run.updated_at = utcnow()
            await db.commit()
        raise HTTPException(status_code=503, detail="Could not queue workflow. Check run status.") from None

    return WorkflowRunResponse.from_orm_run(run)


@router.post("/submit", response_model=WorkflowRunResponse, status_code=status.HTTP_202_ACCEPTED)
async def submit_workflow(
    request: WorkflowSubmitRequest,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(require_auth),
    x_openai_key: str | None = Header(default=None),
) -> WorkflowRunResponse:
    run_id = generate_run_id()
    WORKFLOW_SUBMISSIONS.labels(input_type=request.input_type).inc()

    run = await workflow_service.create_run(
        db=db,
        run_id=run_id,
        input_type=request.input_type,
        raw_input=request.raw_input,
        priority=request.priority,
        user_id=user_id,
    )

    return await _enqueue(db, run, x_openai_key)


@router.post("/{run_id}/retry", response_model=WorkflowRunResponse, status_code=status.HTTP_202_ACCEPTED)
async def retry_workflow(
    run_id: str,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(require_auth),
    x_openai_key: str | None = Header(default=None),
) -> WorkflowRunResponse:
    run = await _owned_for_update(db, run_id, user_id)
    if run.status not in (RunStatus.FAILED.value, RunStatus.DEAD_LETTER.value):
        raise HTTPException(
            status_code=400,
            detail=f"Cannot retry workflow in status '{run.status}'. Only failed or dead_letter runs can be retried.",
        )

    run.final_output = None
    return await _enqueue(db, run, x_openai_key)


class Approval(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action_id: str = Field(pattern=r"^[0-9a-f]{64}$")


@router.post("/{run_id}/approve", response_model=WorkflowRunResponse, status_code=status.HTTP_202_ACCEPTED)
async def approve_workflow(
    run_id: str,
    approval: Approval | None = None,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(require_auth),
    x_openai_key: str | None = Header(default=None),
) -> WorkflowRunResponse:
    """An empty request only approves classification. An action requires its review ID."""
    run = await _owned_for_update(db, run_id, user_id)
    if run.status != RunStatus.NEEDS_REVIEW:
        raise HTTPException(status_code=409, detail="This workflow is not awaiting review.")

    review = ActionReview.model_validate_json(run.final_output) if run.final_output else None
    if review and (not approval or approval.action_id != review.action_id):
        raise HTTPException(status_code=409, detail="Inspect the pending step and submit its action_id.")
    if not review and approval:
        raise HTTPException(status_code=409, detail="This review concerns classification only.")

    return await _enqueue(db, run, x_openai_key, review=review)
