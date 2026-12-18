import hashlib
import json
from datetime import datetime
from typing import Any

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import app.db.session as _db_session
from app.agents.classifier_agent import ClassifierAgent
from app.agents.planner_agent import PlannerAgent
from app.agents.replanner_agent import RePlannerAgent
from app.config import settings
from app.core import executor, planner, router, state_manager
from app.db.models import WorkflowRun, WorkflowStep
from app.services import outbox, workflow_service
from app.services.cache_service import check_cache
from app.services.cache_service import store as cache_store
from app.services.judge_service import evaluate_output
from app.services.llm_service import estimate_cost
from app.services.logging_service import get_logger
from app.services.prometheus_service import WORKFLOW_COMPLETIONS, WORKFLOW_DURATION
from app.services.safety_service import check_safety
from app.services.telemetry_service import get_tracer
from app.tools.delivery import DELIVERY_SCHEMAS, DELIVERY_TOOLS, delivery_key
from app.utils.enums import RunStatus, StepStatus
from app.utils.exceptions import ClassificationError, OrchestratorError, PlanningError
from app.utils.helpers import ms_since
from app.utils.helpers import utcnow as _utcnow

logger = get_logger(__name__)
_tracer = get_tracer(__name__)

_classifier = ClassifierAgent()
_planner = PlannerAgent()
_replanner = RePlannerAgent()


class OrchestratorInput(BaseModel):
    run_id: str
    input_type: str
    raw_input: str
    priority: int = 5
    skip_confidence_check: bool = False  # confidence review never approves a tool
    approved_action_id: str | None = None
    openai_api_key: str | None = None  # per-request BYOK override


class OrchestratorResult(BaseModel):
    run_id: str
    status: RunStatus
    final_output: str | None = None
    steps_completed: int = 0
    steps_total: int = 0
    replan_count: int = 0
    error: str | None = None


class ActionReview(BaseModel):
    """Checkpoint the execution order, including injected steps, in the run row."""

    action_id: str
    step_id: str
    tool_name: str
    remaining: list[str]
    completed: list[str]
    replan_count: int


def action_id(step: WorkflowStep) -> str | None:
    """Scope one approval to the run, exact step, payload and configured destination."""
    data = step.input_data or {}
    name = data.get("tool_name")
    if name not in DELIVERY_TOOLS:
        return None
    args = data.get("tool_arguments") or {}
    key = delivery_key(step.run_id, name, args)
    encoded = json.dumps([key, step.id, name, args], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def _validate_actions(steps: list[dict[str, Any]]) -> None:
    # Reject model-supplied credentials or destinations before saving the plan.
    for step in steps:
        name = step.get("tool_name")
        if name in DELIVERY_TOOLS:
            try:
                DELIVERY_SCHEMAS[name].model_validate(step.get("tool_arguments") or {})
            except ValueError:
                raise PlanningError(f"Invalid arguments for {name}. Check its configured schema.") from None


def _cache_allowed() -> bool:
    # The optional semantic cache has one shared namespace.
    return settings.enable_semantic_cache and "," not in settings.api_keys


async def _resume(db: AsyncSession, input: OrchestratorInput) -> ActionReview | None:
    # Concurrent or late messages must not overwrite a newer review or terminal status.
    result = await db.execute(
        select(WorkflowRun).where(WorkflowRun.id == input.run_id).with_for_update()
    )
    run = result.scalar_one_or_none()
    expected = RunStatus.RUNNING if outbox.current.get() else RunStatus.QUEUED
    if not run or run.status != expected or not run.final_output:
        return None
    review = ActionReview.model_validate_json(run.final_output)
    if review.action_id != input.approved_action_id:
        return None
    run.final_output = None  # consumed in the same commit as RUNNING
    return review


async def run_workflow(input: OrchestratorInput) -> OrchestratorResult:
    """
    Top-level workflow coordinator. Owns the full run lifecycle:
    PENDING → RUNNING → classify → plan → execute ⇄ NEEDS_REVIEW → COMPLETED | FAILED
    """
    run_id = input.run_id
    log = logger.bind(run_id=run_id, input_type=input.input_type)
    log.info("workflow_started")
    _start_time = _utcnow()

    async with _db_session.AsyncSessionFactory() as db:
        outbox.fence(db)
        try:
            review = None
            if input.approved_action_id is not None:
                review = await _resume(db, input)
                if review is None:
                    return OrchestratorResult(
                        run_id=run_id, status=RunStatus.FAILED, error="Stale or invalid action approval."
                    )
            await workflow_service.update_run_status(db, run_id, RunStatus.RUNNING)
            await state_manager.set_status(run_id, RunStatus.RUNNING)

            if review:
                # Continue the already checked plan. Never regenerate it after approval.
                steps = {s.id: s for s in await workflow_service.get_steps(db, run_id)}
                pending = [steps[sid] for sid in [review.step_id, *review.remaining]]
                if (
                    any(step.status != StepStatus.PENDING for step in pending)
                    or action_id(pending[0]) != review.action_id
                ):
                    raise PlanningError("Reviewed action changed. Retry and inspect the new plan.")
                return await _execute_steps(
                    db, input, pending, log, _start_time,
                    completed=[steps[sid] for sid in review.completed],
                    replan_count=review.replan_count,
                )

            # --- Safety gate (runs before any LLM processing) ---
            if settings.enable_safety_check:
                safety_result = await check_safety(input.raw_input)
                if not safety_result.safe:
                    output = (
                        f"Input blocked by safety filter.\n"
                        f"Category: {safety_result.category}\n"
                        f"Reason: {safety_result.reason}"
                    )
                    await workflow_service.update_run_safety(db, run_id, True, safety_result.reason)
                    await workflow_service.update_run_status(db, run_id, RunStatus.SAFETY_BLOCKED, output)
                    await state_manager.set_status(run_id, RunStatus.SAFETY_BLOCKED)
                    log.warning("workflow_safety_blocked", category=safety_result.category)
                    return OrchestratorResult(
                        run_id=run_id,
                        status=RunStatus.SAFETY_BLOCKED,
                        final_output=output,
                    )

            # --- Semantic cache check ---
            if _cache_allowed() and not input.skip_confidence_check:
                cache_hit = await check_cache(input.raw_input)
                if cache_hit:
                    cached_output = (
                        f"{cache_hit.final_output}\n\n"
                        f"[Served from semantic cache — similarity {cache_hit.similarity:.1%} "
                        f"with run {cache_hit.run_id}]"
                    )
                    await workflow_service.update_run_cache_hit(db, run_id, True)
                    await workflow_service.update_run_status(db, run_id, RunStatus.COMPLETED, cached_output)
                    await state_manager.set_status(run_id, RunStatus.COMPLETED)
                    WORKFLOW_COMPLETIONS.labels(input_type=input.input_type, status="completed").inc()
                    log.info("workflow_cache_hit", source_run_id=cache_hit.run_id, similarity=cache_hit.similarity)
                    return OrchestratorResult(
                        run_id=run_id,
                        status=RunStatus.COMPLETED,
                        final_output=cached_output,
                    )

            # --- Step A: Classification ---
            log.info("classification_started")
            try:
                with _tracer.start_as_current_span(
                    "workflow.classify",
                    attributes={"run_id": run_id, "input_type": input.input_type},
                ):
                    classifier_result = await _classifier.run({
                        "raw_input": input.raw_input,
                        "input_type": input.input_type,
                    }, api_key=input.openai_api_key)
                classification = classifier_result.parsed_output

                await workflow_service.record_llm_trace(
                    db=db,
                    run_id=run_id,
                    agent_name="classifier_agent",
                    prompt_summary=f"Classify: {input.raw_input[:100]}",
                    model_name=classifier_result.model_name,
                    tokens_in=classifier_result.tokens_in,
                    tokens_out=classifier_result.tokens_out,
                    latency_ms=classifier_result.latency_ms,
                    estimated_cost_usd=estimate_cost(
                        classifier_result.model_name,
                        classifier_result.tokens_in,
                        classifier_result.tokens_out,
                    ),
                )

                # Confidence gate: low-confidence classifications go to human review
                confidence = classification.get("confidence", 1.0)
                if confidence < settings.confidence_threshold and not input.skip_confidence_check:
                    await workflow_service.update_run_status(db, run_id, RunStatus.NEEDS_REVIEW)
                    await state_manager.set_status(run_id, RunStatus.NEEDS_REVIEW)
                    log.info("workflow_needs_review", confidence=confidence, threshold=settings.confidence_threshold)
                    return OrchestratorResult(
                        run_id=run_id,
                        status=RunStatus.NEEDS_REVIEW,
                        final_output=f"Low classification confidence ({confidence:.0%}). Awaiting human review.",
                    )

                canonical_route = router.get_route(
                    task_type=input.input_type,
                    classification_route=classification.get("route"),
                )
                canonical_tools = router.get_suggested_tools(canonical_route)
                classification["route"] = canonical_route
                classification["suggested_tools"] = canonical_tools

                await state_manager.update_context(run_id, {"classification": classification})
                log.info("classification_done", task_type=classification.get("task_type"), route=canonical_route)

            except ClassificationError as e:
                return await _fail_run(db, run_id, str(e), log, input.input_type)

            # --- Step B: Planning ---
            log.info("planning_started")
            try:
                with _tracer.start_as_current_span(
                    "workflow.plan",
                    attributes={"run_id": run_id, "route": str(classification.get("route"))},
                ):
                    planner_result = await _planner.run({
                        "classification": classification,
                        "raw_input": input.raw_input,
                    }, api_key=input.openai_api_key)
                execution_plan = planner_result.parsed_output

                await workflow_service.record_llm_trace(
                    db=db,
                    run_id=run_id,
                    agent_name="planner_agent",
                    prompt_summary=f"Plan for route: {classification.get('route')}",
                    model_name=planner_result.model_name,
                    tokens_in=planner_result.tokens_in,
                    tokens_out=planner_result.tokens_out,
                    latency_ms=planner_result.latency_ms,
                    estimated_cost_usd=estimate_cost(
                        planner_result.model_name,
                        planner_result.tokens_in,
                        planner_result.tokens_out,
                    ),
                )
                _validate_actions(execution_plan["steps"])
                await state_manager.update_context(run_id, {"execution_plan": execution_plan})

                initial_steps = await planner.create_step_records(db, run_id, execution_plan)
                log.info("planning_done", total_steps=len(initial_steps))

            except PlanningError as e:
                return await _fail_run(db, run_id, str(e), log, input.input_type)

            return await _execute_steps(db, input, initial_steps, log, _start_time)

        except outbox.LostLease:
            raise
        except OrchestratorError as e:
            return await _fail_run(db, run_id, str(e), log, input.input_type)
        except Exception as e:
            log.error("unexpected_error", error=str(e), exc_info=True)
            return await _fail_run(db, run_id, f"Unexpected error: {e}", log, input.input_type)


async def _execute_steps(
    db: AsyncSession,
    input: OrchestratorInput,
    remaining_steps: list[WorkflowStep],
    log: Any,
    _start_time: datetime,
    completed: list[WorkflowStep] | None = None,
    replan_count: int = 0,
) -> OrchestratorResult:
    run_id = input.run_id
    completed = completed or []
    next_order = len(remaining_steps) + len(completed) + 1
    approved = input.approved_action_id
    final_output_parts = [
        f"[{step.step_name}] {step.output_data['summary']}" for step in completed
        if (step.output_data or {}).get("summary")
    ]

    while remaining_steps:
        step = remaining_steps.pop(0)
        required = action_id(step)
        if required and required != approved:
            review = ActionReview(
                action_id=required,
                step_id=step.id,
                tool_name=step.input_data["tool_name"],
                remaining=[s.id for s in remaining_steps],
                completed=[s.id for s in completed],
                replan_count=replan_count,
            )
            output = review.model_dump_json()
            await workflow_service.update_run_status(db, run_id, RunStatus.NEEDS_REVIEW, output)
            await state_manager.set_status(run_id, RunStatus.NEEDS_REVIEW)
            return OrchestratorResult(
                run_id=run_id,
                status=RunStatus.NEEDS_REVIEW,
                final_output=output,
                steps_completed=len(completed),
                steps_total=next_order - 1,
                replan_count=replan_count,
            )
        approved = None
        run_context = await state_manager.get_context(run_id)
        log.info("executing_step", step_name=step.step_name, step_order=step.step_order)

        with _tracer.start_as_current_span(
            "workflow.step",
            attributes={
                "run_id": run_id,
                "step_name": step.step_name,
                "step_order": str(step.step_order),
            },
        ):
            step_output = await executor.execute_step(
                db=db,
                step=step,
                run_context=run_context,
                raw_input=input.raw_input,
                api_key=input.openai_api_key,
            )
        if required and (step_output.get("tool_result") or {}).get("success") is not True:
            raise OrchestratorError("External action did not return a confirmed success.")
        completed.append(step)

        summary = step_output.get("summary", "")
        if summary:
            final_output_parts.append(f"[{step.step_name}] {summary}")

        # --- Re-planning hook ---
        if (
            step_output.get("needs_replan")
            and remaining_steps
            and replan_count < settings.max_replan_depth
        ):
            injected = await _maybe_replan(
                db=db,
                run_id=run_id,
                step_output=step_output,
                remaining_steps=remaining_steps,
                run_context=run_context,
                input=input,
                next_order=next_order,
                log=log,
                api_key=input.openai_api_key,
            )
            if injected:
                # Insert new steps before the remaining plan
                remaining_steps = injected + remaining_steps
                next_order += len(injected)
                replan_count += 1
                log.info("replan_applied", injected=len(injected), replan_count=replan_count)

    # --- Finalization ---
    final_output = "\n\n".join(final_output_parts) if final_output_parts else "Workflow completed."

    # --- LLM-as-judge quality evaluation ---
    quality_score: float | None = None
    if settings.enable_judge:
        judge_result = await evaluate_output(
            input_type=input.input_type,
            raw_input=input.raw_input,
            final_output=final_output,
        )
        if judge_result:
            quality_score = judge_result.overall_score
            await workflow_service.update_run_quality(
                db, run_id, judge_result.overall_score, judge_result.dimensions
            )
            log.info("judge_score", overall=judge_result.overall_score)

    await workflow_service.update_run_status(db, run_id, RunStatus.COMPLETED, final_output)
    await state_manager.set_status(run_id, RunStatus.COMPLETED)
    duration_s = ms_since(_start_time) / 1000
    WORKFLOW_COMPLETIONS.labels(input_type=input.input_type, status="completed").inc()
    WORKFLOW_DURATION.labels(input_type=input.input_type).observe(duration_s)

    # A past delivery must never stand in for a new one.
    if _cache_allowed() and not input.approved_action_id:
        await cache_store(
            run_id=run_id,
            raw_input=input.raw_input,
            final_output=final_output,
            quality_score=quality_score,
        )

    log.info("workflow_completed", steps_completed=len(completed), replan_count=replan_count)

    return OrchestratorResult(
        run_id=run_id,
        status=RunStatus.COMPLETED,
        final_output=final_output,
        steps_completed=len(completed),
        steps_total=len(completed),  # reflects actual steps run including dynamic ones
        replan_count=replan_count,
    )


async def _maybe_replan(
    db: AsyncSession,
    run_id: str,
    step_output: dict[str, Any],
    remaining_steps: list[WorkflowStep],
    run_context: dict[str, Any],
    input: OrchestratorInput,
    next_order: int,
    log: Any,
    api_key: str | None = None,
) -> list[WorkflowStep]:
    """
    Calls the RePlannerAgent to decide if new steps should be injected.
    Returns the list of newly created WorkflowStep records (may be empty).
    """
    try:
        replan_result = await _replanner.run({
            "raw_input": input.raw_input,
            "classification": run_context.get("classification", {}),
            "trigger_step": {
                "step_name": step_output.get("step_name"),
                "summary": step_output.get("summary"),
                "key_findings": step_output.get("key_findings"),
                "severity": step_output.get("severity"),
                "next_action": step_output.get("next_action"),
            },
            "completed_steps": run_context.get("completed_steps", []),
            "remaining_steps": [
                {
                    "step_name": s.step_name,
                    "description": (s.input_data or {}).get("description", ""),
                }
                for s in remaining_steps
            ],
        }, api_key=api_key)

        await workflow_service.record_llm_trace(
            db=db,
            run_id=run_id,
            agent_name="replanner_agent",
            prompt_summary=f"Replan after: {step_output.get('step_name')}",
            model_name=replan_result.model_name,
            tokens_in=replan_result.tokens_in,
            tokens_out=replan_result.tokens_out,
            latency_ms=replan_result.latency_ms,
            estimated_cost_usd=estimate_cost(
                replan_result.model_name,
                replan_result.tokens_in,
                replan_result.tokens_out,
            ),
        )

        decision = replan_result.parsed_output
        if not decision.get("should_replan") or not decision.get("new_steps"):
            log.info("replan_declined", reason=decision.get("reason", ""))
            return []

        _validate_actions(decision["new_steps"])
        new_steps = await planner.create_replan_steps(
            db=db,
            run_id=run_id,
            new_steps=decision["new_steps"],
            step_order_offset=next_order,
        )
        return new_steps

    except PlanningError:
        raise
    except Exception as e:
        # Re-planning failure is non-fatal — continue with the original remaining steps
        log.warning("replan_failed", error=str(e))
        return []


async def _fail_run(db: AsyncSession, run_id: str, error: str, log: Any, input_type: str = "unknown") -> OrchestratorResult:
    log.error("workflow_failed", error=error)
    try:
        await workflow_service.update_run_status(db, run_id, RunStatus.FAILED)
        await state_manager.set_status(run_id, RunStatus.FAILED)
        WORKFLOW_COMPLETIONS.labels(input_type=input_type, status="failed").inc()
    except Exception:
        pass
    return OrchestratorResult(run_id=run_id, status=RunStatus.FAILED, error=error)
