from typing import Any, ClassVar

from pydantic import BaseModel

from app.config import settings
from app.tools.base import BaseTool, ToolResult
from app.tools.delivery import SlackNotificationInput, not_sent, request_delivery

_SEVERITY_COLORS = {
    "critical": "#FF0000",
    "high": "#FF6600",
    "medium": "#FFCC00",
    "low": "#36A64F",
    "info": "#36A64F",
}


class SlackNotificationTool(BaseTool):
    name: ClassVar[str] = "slack_notification"
    description: ClassVar[str] = "Sends a severity-coded message to the configured Slack channel."
    input_schema: ClassVar[type[BaseModel]] = SlackNotificationInput

    async def execute(self, arguments: dict[str, Any]) -> ToolResult:
        try:
            args = SlackNotificationInput.model_validate(arguments)
        except ValueError:
            return not_sent(self.name, "Invalid Slack arguments")

        title = args.title or f"AI Ops Alert — {args.severity.upper()}"
        attachment = {
            "color": _SEVERITY_COLORS[args.severity],
            "title": title,
            "text": args.message,
            "footer": f"run_id: {args.run_id}" if args.run_id else "AI Workflow Orchestrator",
        }
        result = await request_delivery(
            self.name,
            settings.slack_webhook_url,
            {"attachments": [attachment]},
            args.timeout_seconds,
        )
        if result.success:
            result.output.update(title=title, severity=args.severity)
        return result
