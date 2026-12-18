from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import LLMTrace, ToolCall, WorkflowRun, WorkflowStep
from app.utils.enums import RunStatus, StepStatus
from app.utils.exceptions import WorkflowNotFoundError
from app.utils.helpers import generate_step_id, generate_trace_id, utcnow


async def create_run(
    db: AsyncSession,
    run_id: str,
    input_type: str,
    raw_input: str,
    priority: int,
    user_id: str | None = None,
    *, commit: bool = True,
) -> WorkflowRun:
    now = utcnow()
    run = WorkflowRun(
        id=run_id,
        input_type=input_type,
        raw_input=raw_input,
        status=RunStatus.PENDING,
        priority=priority,
        user_id=user_id,
        created_at=now,
        updated_at=now,
    )
    db.add(run)
    if commit:
        await db.commit()
    else:
        await db.flush()
    return run


async def get_run(db: AsyncSession, run_id: str) -> WorkflowRun:
    result = await db.execute(select(WorkflowRun).where(WorkflowRun.id == run_id))
    run = result.scalar_one_or_none()
    if run is None:
        raise WorkflowNotFoundError(run_id)
    return run


async def update_run_status(
    db: AsyncSession, run_id: str, status: RunStatus, final_output: str | None = None
) -> None:
    run = await get_run(db, run_id)
    run.status = status
    run.updated_at = utcnow()
    if status not in (RunStatus.PENDING, RunStatus.QUEUED, RunStatus.RUNNING):
        db.info["close_job"] = True
    if final_output is not None:
        run.final_output = final_output
    await db.commit()


async def create_step(
    db: AsyncSession,
    run_id: str,
    step_name: str,
    step_order: int,
    input_data: dict[str, Any] | None = None,
) -> WorkflowStep:
    step = WorkflowStep(
        id=generate_step_id(),
        run_id=run_id,
        step_name=step_name,
        step_order=step_order,
        status=StepStatus.PENDING,
        input_data=input_data,
    )
    db.add(step)
    await db.commit()
    await db.refresh(step)
    return step


async def start_step(db: AsyncSession, step_id: str) -> None:
    result = await db.execute(select(WorkflowStep).where(WorkflowStep.id == step_id))
    step = result.scalar_one_or_none()
    if step:
        step.status = StepStatus.RUNNING
        step.started_at = utcnow()
        await db.commit()


async def complete_step(
    db: AsyncSession,
    step_id: str,
    output_data: dict[str, Any],
    status: StepStatus = StepStatus.COMPLETED,
) -> None:
    result = await db.execute(select(WorkflowStep).where(WorkflowStep.id == step_id))
    step = result.scalar_one_or_none()
    if step:
        step.status = status
        step.output_data = output_data
        step.completed_at = utcnow()
        await db.commit()


async def fail_step(db: AsyncSession, step_id: str, error_message: str) -> None:
    result = await db.execute(select(WorkflowStep).where(WorkflowStep.id == step_id))
    step = result.scalar_one_or_none()
    if step:
        step.status = StepStatus.FAILED
        step.error_message = error_message
        step.completed_at = utcnow()
        await db.commit()


async def get_steps(db: AsyncSession, run_id: str) -> list[WorkflowStep]:
    result = await db.execute(
        select(WorkflowStep)
        .where(WorkflowStep.run_id == run_id)
        .order_by(WorkflowStep.step_order)
    )
    return list(result.scalars().all())


async def record_tool_call(
    db: AsyncSession,
    run_id: str,
    step_id: str | None,
    tool_name: str,
    arguments: dict[str, Any] | None,
    result: dict[str, Any] | None,
    success: bool,
    latency_ms: int,
) -> None:
    tool_call = ToolCall(
        id=generate_trace_id(),
        run_id=run_id,
        step_id=step_id,
        tool_name=tool_name,
        arguments=arguments,
        result=result,
        success=success,
        latency_ms=latency_ms,
    )
    db.add(tool_call)
    await db.commit()


async def record_llm_trace(
    db: AsyncSession,
    run_id: str,
    agent_name: str,
    prompt_summary: str,
    model_name: str,
    tokens_in: int,
    tokens_out: int,
    latency_ms: int,
    estimated_cost_usd: float = 0.0,
) -> None:
    trace = LLMTrace(
        id=generate_trace_id(),
        run_id=run_id,
        agent_name=agent_name,
        prompt_summary=prompt_summary,
        model_name=model_name,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        latency_ms=latency_ms,
        estimated_cost_usd=estimated_cost_usd,
    )
    db.add(trace)
    await db.commit()


async def get_review_queue(db: AsyncSession, user_id: str) -> list[WorkflowRun]:
    """Return this owner's pending reviews in priority and creation order."""
    result = await db.execute(
        select(WorkflowRun)
        .where(WorkflowRun.user_id == user_id, WorkflowRun.status == RunStatus.NEEDS_REVIEW.value)
        .order_by(WorkflowRun.priority.asc(), WorkflowRun.created_at.asc())
    )
    return list(result.scalars().all())


async def reset_run_for_retry(db: AsyncSession, run_id: str) -> None:
    run = await get_run(db, run_id)
    run.status = RunStatus.PENDING
    run.updated_at = utcnow()
    run.final_output = None
    await db.commit()


async def update_run_quality(
    db: AsyncSession,
    run_id: str,
    quality_score: float,
    quality_breakdown: dict,
) -> None:
    run = await get_run(db, run_id)
    run.quality_score = quality_score
    run.quality_breakdown = quality_breakdown
    run.updated_at = utcnow()
    await db.commit()


async def update_run_safety(
    db: AsyncSession,
    run_id: str,
    flagged: bool,
    reason: str | None,
) -> None:
    run = await get_run(db, run_id)
    run.safety_flagged = flagged
    run.safety_reason = reason
    run.updated_at = utcnow()
    await db.commit()


async def update_run_cache_hit(db: AsyncSession, run_id: str, cache_hit: bool) -> None:
    run = await get_run(db, run_id)
    run.cache_hit = cache_hit
    run.updated_at = utcnow()
    await db.commit()
