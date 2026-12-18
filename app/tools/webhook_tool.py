from typing import Any, ClassVar

from pydantic import BaseModel

from app.config import settings
from app.tools.base import BaseTool, ToolResult
from app.tools.delivery import WebhookInput, not_sent, request_delivery


class WebhookTool(BaseTool):
    name: ClassVar[str] = "webhook"
    description: ClassVar[str] = "Sends a structured notification to the configured HTTPS endpoint."
    input_schema: ClassVar[type[BaseModel]] = WebhookInput

    async def execute(self, arguments: dict[str, Any]) -> ToolResult:
        try:
            args = WebhookInput.model_validate(arguments)
        except ValueError:
            return not_sent(self.name, "Invalid webhook arguments")
        return await request_delivery(
            self.name, settings.webhook_url, args.payload, args.timeout_seconds, args.method
        )
