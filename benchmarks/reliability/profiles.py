"""Synthetic action profiles for the matrix and replay stress tests."""

from contextlib import ExitStack, contextmanager
from unittest.mock import patch

import httpx

from app.config import settings
from app.tools.base import tool_registry
from app.tools.pagerduty_tool import PagerDutyIncidentTool
from app.tools.slack_tool import SlackNotificationTool
from app.tools.webhook_tool import WebhookTool

TOOLS = {
    "post": "webhook",
    "get": "webhook",
    "slack": "slack_notification",
    "trigger": "pagerduty_incident",
    "acknowledge": "pagerduty_incident",
    "resolve": "pagerduty_incident",
}
DESTINATIONS = {
    "webhook_url": "https://webhook.example.invalid/alerts",
    "slack_webhook_url": "https://slack.example.invalid/alerts",
    "pagerduty_routing_key": "fixture-routing-key",
}


def arguments(profile, incident):
    if profile == "post":
        return {"payload": {"incident": incident, "counts": {"errors": 3, "warnings": 2}}}
    if profile == "get":
        return {"method": "GET", "payload": {"incident": incident, "area": "triage & ops"}}
    if profile == "slack":
        return {"message": incident, "severity": "high", "title": "Connection refused"}
    return {"summary": incident, "action": profile, "dedup_key": incident, "severity": "critical"}


def receipt(profile):
    if profile == "slack":
        return httpx.Response(200, text="ok")
    if profile in ("get", "post"):
        return httpx.Response(204)
    return httpx.Response(202, json={"status": "success"})


@contextmanager
def offline_tools():
    with ExitStack() as stack:
        stack.enter_context(patch.multiple(settings, **DESTINATIONS, max_tool_retries=3))
        for tool in (WebhookTool(), SlackNotificationTool(), PagerDutyIncidentTool()):
            stack.enter_context(tool_registry.override(tool.name, tool))
        yield
