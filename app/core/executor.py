import asyncio
from typing import Any

from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.executor_agent import ExecutorAgent
from app.agents.fallback_agent import FallbackAgent
from app.config import settings
from app.core import state_manager
from app.db.models import ToolCall, WorkflowStep
from app.services import workflow_service
from app.services.llm_service import estimate_cost
from app.services.logging_service import get_logger
from app.tools.base import BaseTool, ToolResult, tool_registry
from app.tools.delivery import DELIVERY_TOOLS, delivery_key
from app.utils.enums import StepStatus
from app.utils.exceptions import ToolExecutionError
from app.utils.helpers import ms_since, utcnow

logger = get_logger(__name__)

_executor_agent = ExecutorAgent()
_fallback_agent = FallbackAgent()


async def execute_step(
    db: AsyncSession,
    step: WorkflowStep,
    run_context: dict[str, Any],
    raw_input: str,
    api_key: str | None = None,
) -> dict[str, Any]:
    """
    Executes a single workflow step with tool call + executor agent synthesis.
    Notifications use the actual HTTP receipt, never an LLM-generated delivery claim.
    """
    run_id = step.run_id
    step_id = step.id
    step_input = step.input_data or {}
    tool_name = step_input.get("tool_name")
    tool_arguments = step_input.get("tool_arguments") or {}

    await workflow_service.start_step(db, step_id)
    log = logger.bind(run_id=run_id, step_id=step_id, step_name=step.step_name)
    log.info("step_started", tool_name=tool_name)

    tool_result: dict[str, Any] | None = None

    # --- Tool execution with retries ---
    if tool_name:
        try:
            tool_result = await _execute_tool_with_retries(
                db, run_id, step_id, tool_name, tool_arguments, log
            )
            if not tool_result["success"]:
                raise ToolExecutionError(
                    tool_name, tool_result["error"] or "Tool rejected the action"
                )
        except ToolExecutionError as exc:
            if tool_name in DELIVERY_TOOLS and tool_result is not None:
                # Keep the structured failure available through GET /steps as well as ToolCall.
                step.output_data = {"tool_result": tool_result}
            await workflow_service.fail_step(db, step_id, str(exc))
            raise

        if tool_name in DELIVERY_TOOLS:
            receipt = tool_result["output"]
            message = "Reused existing receipt" if receipt.get("duplicate") else "Request accepted"
            summary = f"{tool_name}: {message} (HTTP {receipt['status_code']})."
            output = {"summary": summary, "tool_result": tool_result}
            await workflow_service.complete_step(db, step_id, output)
            await state_manager.append_completed_step(
                run_id, {"step_name": step.step_name, "summary": summary}
            )
            return output

    # --- Executor agent synthesis ---
    try:
        agent_result = await _executor_agent.run(
            {
                "step": {
                    "step_name": step.step_name,
                    "step_order": step.step_order,
                    "description": step_input.get("description", ""),
                },
                "tool_result": tool_result,
                "run_context": run_context,
                "raw_input": raw_input,
            },
            api_key=api_key,
        )

        await workflow_service.record_llm_trace(
            db=db,
            run_id=run_id,
            agent_name="executor_agent",
            prompt_summary=f"Execute step: {step.step_name}",
            model_name=agent_result.model_name,
            tokens_in=agent_result.tokens_in,
            tokens_out=agent_result.tokens_out,
            latency_ms=agent_result.latency_ms,
            estimated_cost_usd=estimate_cost(
                agent_result.model_name,
                agent_result.tokens_in,
                agent_result.tokens_out,
            ),
        )

        output = agent_result.parsed_output
        output["tool_result"] = tool_result

        await workflow_service.complete_step(db, step_id, output)
        await state_manager.append_completed_step(
            run_id,
            {
                "step_name": step.step_name,
                "summary": output.get("summary", ""),
                "severity": output.get("severity"),
            },
        )

        log.info("step_completed", summary=output.get("summary", "")[:100])
        return output

    except Exception as e:
        log.warning("executor_agent_failed", error=str(e), step_name=step.step_name)
        return await _run_fallback(
            db=db,
            step=step,
            failure_reason=str(e),
            raw_input=raw_input,
            run_id=run_id,
            log=log,
        )


async def _execute_tool_with_retries(
    db: AsyncSession,
    run_id: str,
    step_id: str,
    tool_name: str,
    tool_arguments: dict[str, Any],
    log: Any,
) -> dict[str, Any]:
    try:
        tool = tool_registry.get(tool_name)
    except KeyError as exc:
        raise ToolExecutionError(tool_name, "Tool not registered") from exc

    max_attempts = min(5, max(1, settings.max_tool_retries))
    if tool_name in DELIVERY_TOOLS:
        try:
            result = await _deliver_once(db, run_id, step_id, tool, tool_arguments, max_attempts)
        except SQLAlchemyError as exc:
            # A commit may have succeeded on the server despite a lost connection.
            # Never rerun an external action solely because its receipt could not be saved.
            await db.rollback()
            raise ToolExecutionError(
                tool_name, "Cannot confirm delivery record. Check destination."
            ) from exc
        return result.model_dump()

    for attempt in range(1, max_attempts + 1):
        try:
            tool_result = await tool.execute(tool_arguments)
            break
        except Exception as exc:
            log.warning("tool_attempt_failed", tool=tool_name, attempt=attempt, error=str(exc))
            if attempt == max_attempts:
                raise ToolExecutionError(tool_name, str(exc)) from exc
            await asyncio.sleep(2 ** (attempt - 1))

    await workflow_service.record_tool_call(
        db=db,
        run_id=run_id,
        step_id=step_id,
        tool_name=tool_name,
        arguments=tool_arguments,
        result=tool_result.output,
        success=tool_result.success,
        latency_ms=tool_result.latency_ms,
    )
    return tool_result.model_dump()


async def _deliver_once(
    db: AsyncSession,
    run_id: str,
    step_id: str,
    tool: BaseTool,
    arguments: dict[str, Any],
    max_attempts: int,
) -> ToolResult:
    """Reserve before I/O. A worker crash leaves an unknown result for manual reconciliation."""
    key = delivery_key(run_id, tool.name, arguments)
    unknown = "Delivery in progress or unconfirmed. Check the destination before resending."
    claim = (
        insert(ToolCall)
        .values(
            id=key,
            run_id=run_id,
            step_id=step_id,
            tool_name=tool.name,
            arguments=None,
            success=False,
            latency_ms=0,
            result={"delivery": "unknown", "error": unknown},
        )
        .on_conflict_do_nothing(index_elements=[ToolCall.id])
        .returning(ToolCall.id)
    )
    claimed = (await db.execute(claim)).scalar_one_or_none()
    await db.commit()

    if claimed is None:
        previous = await db.get(ToolCall, key, populate_existing=True)
        if previous is None:
            raise ToolExecutionError(tool.name, "Missing delivery record")
        receipt = dict(previous.result or {})
        error = receipt.pop("error", None)
        return ToolResult(
            tool_name=tool.name,
            success=previous.success,
            output={**receipt, "duplicate": True},
            error=error,
            latency_ms=0,
        )

    start = utcnow()
    for attempt in range(1, max_attempts + 1):
        try:
            result = await tool.execute(arguments)
        except Exception:
            result = ToolResult(
                tool_name=tool.name,
                success=False,
                output={"delivery": "unknown"},
                error=unknown,
                latency_ms=ms_since(start),
            )
        if result.output.get("reason") != "connect" or attempt == max_attempts:
            break
        await asyncio.sleep(2 ** (attempt - 1))

    result.latency_ms = ms_since(start)
    # A validation/configuration failure never reached the transport.
    blocked = (
        result.output.get("delivery") == "not_sent" and result.output.get("reason") != "connect"
    )
    result.output["attempts"] = attempt - int(blocked)
    await db.execute(
        update(ToolCall)
        .where(ToolCall.id == key)
        .values(
            result={**result.output, "error": result.error},
            success=result.success,
            latency_ms=result.latency_ms,
        )
    )
    await db.commit()
    return result


async def _run_fallback(
    db: AsyncSession,
    step: WorkflowStep,
    failure_reason: str,
    raw_input: str,
    run_id: str,
    log: Any,
    api_key: str | None = None,
) -> dict[str, Any]:
    log.warning("invoking_fallback_agent", step_name=step.step_name)
    try:
        fallback_result = await _fallback_agent.run(
            {
                "step_name": step.step_name,
                "failure_reason": failure_reason,
                "original_input": raw_input,
            },
            api_key=api_key,
        )
        output = fallback_result.parsed_output
        output["_fallback_used"] = True

        await workflow_service.complete_step(db, step.id, output, status=StepStatus.SKIPPED)
        log.info("fallback_step_skipped", step_name=step.step_name)
        return output

    except Exception as fallback_error:
        log.error("fallback_agent_failed", error=str(fallback_error))
        error_output = {
            "summary": f"Step '{step.step_name}' failed and fallback also failed.",
            "key_findings": [],
            "next_action": "Manual review required",
            "_fallback_used": True,
            "_error": str(fallback_error),
        }
        await workflow_service.complete_step(db, step.id, error_output, status=StepStatus.SKIPPED)
        return error_output
