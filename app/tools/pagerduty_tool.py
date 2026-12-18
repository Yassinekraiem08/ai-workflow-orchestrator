from typing import Any, ClassVar

from pydantic import BaseModel

from app.config import settings
from app.tools.base import BaseTool, ToolResult
from app.tools.delivery import PagerDutyIncidentInput, not_sent, request_delivery

_PAGERDUTY_EVENTS_URL = "https://events.pagerduty.com/v2/enqueue"


class PagerDutyIncidentTool(BaseTool):
    name: ClassVar[str] = "pagerduty_incident"
    description: ClassVar[str] = (
        "Triggers a PagerDuty incident or acknowledges/resolves one by dedup_key."
    )
    input_schema: ClassVar[type[BaseModel]] = PagerDutyIncidentInput

    async def execute(self, arguments: dict[str, Any]) -> ToolResult:
        try:
            args = PagerDutyIncidentInput.model_validate(arguments)
        except ValueError:
            return not_sent(self.name, "Invalid PagerDuty arguments")
        if not settings.pagerduty_routing_key:
            return not_sent(self.name, "Configure a PagerDuty routing key before sending")

        payload: dict[str, Any] = {
            "routing_key": settings.pagerduty_routing_key,
            "event_action": args.action,
            "payload": {
                "summary": args.summary,
                "source": args.source,
                "severity": args.severity,
                "custom_details": args.details,
            },
        }
        if args.dedup_key:
            payload["dedup_key"] = args.dedup_key
        result = await request_delivery(
            self.name, _PAGERDUTY_EVENTS_URL, payload, args.timeout_seconds
        )
        if result.success:
            result.output.update(
                action=args.action, severity=args.severity, dedup_key=args.dedup_key
            )
        return result
