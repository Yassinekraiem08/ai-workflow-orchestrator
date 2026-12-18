from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field, field_validator

from app.utils.enums import RunStatus, StepStatus

# --- Requests ---

class WorkflowSubmitRequest(BaseModel):
    input_type: str
    raw_input: str = Field(..., min_length=1, max_length=10_000)
    priority: int = Field(default=5, ge=1, le=10)

    @field_validator("input_type")
    @classmethod
    def validate_input_type(cls, v: str) -> str:
        from app.services.config_loader import get_config
        config = get_config()
        if v not in config.input_types:
            valid = list(config.input_types.keys())
            raise ValueError(f"input_type '{v}' is not configured. Valid types: {valid}")
        return v


class WorkflowRetryRequest(BaseModel):
    pass  # No body needed; run_id comes from path


# --- Responses ---

class WorkflowRunResponse(BaseModel):
    model_config = {"from_attributes": True}

    run_id: str
    status: RunStatus
    input_type: str
    priority: int
    user_id: str | None = None
    created_at: datetime
    updated_at: datetime
    final_output: str | None = None
    quality_score: float | None = None
    quality_breakdown: dict[str, Any] | None = None
    cache_hit: bool = False
    safety_flagged: bool = False

    @classmethod
    def from_orm_run(cls, run: Any) -> "WorkflowRunResponse":
        return cls(
            run_id=run.id,
            status=run.status,
            input_type=run.input_type,
            priority=run.priority,
            user_id=getattr(run, "user_id", None),
            created_at=run.created_at,
            updated_at=run.updated_at,
            final_output=run.final_output,
            quality_score=getattr(run, "quality_score", None),
            quality_breakdown=getattr(run, "quality_breakdown", None),
            cache_hit=getattr(run, "cache_hit", False),
            safety_flagged=getattr(run, "safety_flagged", False),
        )


class WorkflowStepResponse(BaseModel):
    model_config = {"from_attributes": True}

    step_id: str
    step_name: str
    step_order: int
    status: StepStatus
    input_data: dict[str, Any] | None = None
    output_data: dict[str, Any] | None = None
    error_message: str | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None

    @classmethod
    def from_orm_step(cls, step: Any) -> "WorkflowStepResponse":
        return cls(
            step_id=step.id,
            step_name=step.step_name,
            step_order=step.step_order,
            status=step.status,
            input_data=step.input_data,
            output_data=step.output_data,
            error_message=step.error_message,
            started_at=step.started_at,
            completed_at=step.completed_at,
        )


class WorkflowStepsResponse(BaseModel):
    run_id: str
    steps: list[WorkflowStepResponse]


class HealthResponse(BaseModel):
    status: str
    version: str = "1.0.0"


class FailureBreakdown(BaseModel):
    by_status: dict[str, int]
    by_tool: dict[str, int]


class QueueMetrics(BaseModel):
    depth: int
    pending: int
    published: int
    running: int
    expired_leases: int
    window_seconds: int
    completed_runs: int
    failed_runs: int
    completions_per_minute: float
    p95_completion_ms: float | None


class MetricsResponse(BaseModel):
    queue: QueueMetrics | None = None
    total_runs: int
    completed_runs: int
    failed_runs: int
    success_rate: float
    avg_latency_ms: float
    total_tokens_in: int
    total_tokens_out: int
    total_cost_usd: float = 0.0
    failure_breakdown: FailureBreakdown
    avg_quality_score: float | None = None
    cache_hit_rate: float = 0.0
    safety_violations: int = 0
