"""Run against the original checkout or the revised one. No workflow or network."""

import asyncio
import json
from contextlib import nullcontext
from unittest.mock import patch

import httpx

from app.config import settings
from app.tools.webhook_tool import WebhookTool


async def probe():
    url = "https://hooks.example.com/alert"
    arguments = {"payload": {"incident": "INC-42"}}
    if hasattr(settings, "webhook_url"):
        config = patch.object(settings, "webhook_url", url)
    else:
        arguments["url"] = url
        config = nullcontext()

    attempts = 0

    def timeout(request):
        nonlocal attempts
        attempts += 1
        raise httpx.ReadTimeout("receipt lost", request=request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(timeout))
    with config, patch.object(httpx, "AsyncClient", return_value=client):
        result = await WebhookTool().execute(arguments)
    return {
        "fault": "ReadTimeout",
        "attempts": attempts,
        "reported_success": result.success,
        "reported_status_code": result.output.get("status_code"),
        "delivery": result.output.get("delivery")
        or result.output.get("response_body", {}).get("status"),
    }


if __name__ == "__main__":
    print(json.dumps(asyncio.run(probe())))
