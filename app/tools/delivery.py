"""Outbound actions share validation, a stable identity and receipt semantics."""

import hashlib
import json
from typing import Any, Literal, Self

import httpx
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.config import settings
from app.tools.base import ToolResult
from app.utils.helpers import ms_since, utcnow


class DeliveryInput(BaseModel):
    # The planner never chooses a destination or supplies a credential.
    model_config = ConfigDict(extra="forbid")
    timeout_seconds: int = Field(default=10, ge=1, le=30)


class WebhookInput(DeliveryInput):
    payload: dict[str, Any]
    method: Literal["GET", "POST"] = "POST"


class SlackNotificationInput(DeliveryInput):
    message: str = Field(min_length=1)
    title: str = ""
    severity: Literal["critical", "high", "medium", "low", "info"] = "info"
    run_id: str = ""


class PagerDutyIncidentInput(DeliveryInput):
    summary: str = Field(min_length=1)
    severity: Literal["critical", "error", "warning", "info"] = "error"
    source: str = "ai-workflow-orchestrator"
    action: Literal["trigger", "acknowledge", "resolve"] = "trigger"
    dedup_key: str = ""
    details: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def require_incident_id(self) -> Self:
        if self.action != "trigger" and not self.dedup_key.strip():
            raise ValueError("Acknowledging or resolving an incident requires a dedup_key")
        return self


DELIVERY_SCHEMAS = {
    "webhook": WebhookInput,
    "slack_notification": SlackNotificationInput,
    "pagerduty_incident": PagerDutyIncidentInput,
}
DELIVERY_TOOLS = frozenset(DELIVERY_SCHEMAS)


def delivery_key(run_id: str, tool_name: str, arguments: dict[str, Any]) -> str:
    """Same action across replans and worker restarts, independent of step ID or timeout."""
    destination = {
        "webhook": settings.webhook_url,
        "slack_notification": settings.slack_webhook_url,
        "pagerduty_incident": settings.pagerduty_routing_key,
    }[tool_name]
    try:
        args = DELIVERY_SCHEMAS[tool_name].model_validate(arguments)
        normalized = args.model_dump(exclude={"timeout_seconds"})
    except ValueError:
        normalized = arguments
    encoded = json.dumps([run_id, tool_name, destination, normalized], sort_keys=True)
    return hashlib.sha256(encoded.encode()).hexdigest()[:32]


def not_sent(name: str, error: str) -> ToolResult:
    return ToolResult(
        tool_name=name, success=False, output={"delivery": "not_sent"}, error=error, latency_ms=0
    )


async def request_delivery(
    name: str,
    url: str,
    payload: dict[str, Any],
    timeout: int,
    method: str = "POST",
) -> ToolResult:
    """Report only what the receiver acknowledged. Never echo a URL, key or response body."""
    if not url or not url.startswith("https://"):
        return not_sent(name, "Configure an HTTPS destination before sending")

    start = utcnow()
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
            if method == "POST":
                response = await client.post(url, json=payload)
            else:
                response = await client.get(url, params=payload)
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
        # Only these transport failures are known to precede the HTTP send.
        result = not_sent(name, "Could not connect to the notification service")
        result.output["reason"] = "connect"
        result.latency_ms = ms_since(start)
        return result
    except Exception as exc:
        reason = "timed out" if isinstance(exc, httpx.TimeoutException) else "failed"
        return ToolResult(
            tool_name=name,
            success=False,
            output={"delivery": "unknown"},
            error=f"Request {reason}. Check the destination before resending.",
            latency_ms=ms_since(start),
        )

    status = response.status_code
    accepted = 200 <= status < 300
    if accepted and name in {"slack_notification", "pagerduty_incident"}:
        try:
            body = response.json()
        except ValueError:
            body = {}
        if name == "slack_notification":
            accepted = response.text.strip() == "ok" or (
                isinstance(body, dict) and body.get("ok") is True
            )
        else:
            accepted = isinstance(body, dict) and body.get("status") == "success"

    return ToolResult(
        tool_name=name,
        success=accepted,
        output={"delivery": "accepted" if accepted else "rejected", "status_code": status},
        error=None if accepted else f"Notification not acknowledged (HTTP {status})",
        latency_ms=ms_since(start),
    )
