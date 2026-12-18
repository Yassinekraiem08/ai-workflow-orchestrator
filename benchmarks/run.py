"""Run the fixed delivery suite in process, with no network or inference."""

import argparse
import asyncio
import hashlib
import json
import math
import platform
import sqlite3
from contextlib import ExitStack
from functools import partial
from pathlib import Path
from time import perf_counter_ns
from unittest.mock import AsyncMock, patch

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import routes_workflows as routes
from app.config import settings
from app.core import executor, orchestrator, state_manager
from app.db import session
from app.db.models import Base, ToolCall
from app.services import llm_service, outbox
from app.services import workflow_service as service
from app.tools.base import tool_registry
from app.tools.pagerduty_tool import PagerDutyIncidentTool
from app.tools.slack_tool import SlackNotificationTool
from app.tools.webhook_tool import WebhookTool
from app.utils.exceptions import ToolExecutionError
from app.workers.tasks import run_job

ROOT = Path(__file__).parent
SUITE_HASH = "ac77307e969f6ac20e524de633b16ce204ef4891b49410d59a4cffa5a016f045"
DESTINATIONS = {
    "webhook_url": "https://hooks.example.com/alert",
    "slack_webhook_url": "https://hooks.slack.com/services/test",
    "pagerduty_routing_key": "fake-key",
}
INCIDENT = "INC-42"


def cases():
    source = (ROOT / "cases.json").read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(source).hexdigest() != SUITE_HASH:
        raise ValueError(
            "The frozen delivery-v1 cases changed. Version the suite before rerunning."
        )
    return json.loads(source)


def check(actual, expected, label):
    if actual != expected:
        raise AssertionError(f"{label}: expected {expected!r}, got {actual!r}")


class Receiver:
    """Supply faults at the httpx transport boundary. Count even unexpected requests."""

    def __init__(self, events):
        self.events = events
        self.requests = []
        self.statuses = []

    def __call__(self, request):
        self.requests.append(request)
        event = self.events[len(self.requests) - 1]
        if isinstance(event, int):
            response = httpx.Response(event, headers={"Location": "https://elsewhere.example.com/"})
        elif event == "slack_ok":
            response = httpx.Response(200, text="ok")
        elif event == "slack_json":
            response = httpx.Response(200, json={"ok": True})
        elif event == "slack_no":
            response = httpx.Response(200, json={"ok": False})
        elif event == "pd_ok":
            response = httpx.Response(202, json={"status": "success"})
        else:
            raise getattr(httpx, event)("injected fault", request=request)
        self.statuses.append(response.status_code)
        return response

    def verify(self, case):
        check(len(self.requests), case["attempts"], "transport attempts")
        for index, request in enumerate(self.requests):
            check(request.method, "POST", "method")
            payload = json.loads(request.content)
            if case["tool"] == "webhook":
                check(str(request.url), DESTINATIONS["webhook_url"], "webhook URL")
                changed = index and case.get("mode") == "new_body"
                check(payload, {"incident": "INC-43" if changed else INCIDENT}, "webhook body")
            elif case["tool"] == "slack_notification":
                check(str(request.url), DESTINATIONS["slack_webhook_url"], "Slack URL")
                check(payload["attachments"][0]["text"], INCIDENT, "Slack text")
            else:
                check(str(request.url), "https://events.pagerduty.com/v2/enqueue", "PagerDuty URL")
                check(payload["routing_key"], DESTINATIONS["pagerduty_routing_key"], "routing key")
                check(payload["event_action"], "trigger", "PagerDuty action")
                check(payload["payload"]["summary"], INCIDENT, "PagerDuty summary")


async def exercise_steps(case, sessions, args):
    """Use fresh ORM sessions to avoid accidentally testing an in-process object cache."""
    mode = case.get("mode")
    run_id, name = case["id"], case["tool"]
    attempts = 2 if case["group"] == "replay" else 1
    distinct = mode in ("new_body", "new_run")
    for order in range(1, attempts + 1):
        async with sessions() as db:
            if order == 2:
                if mode == "new_run":
                    run_id += "-2"
                    await service.create_run(db, run_id, "log", INCIDENT, 1, user_id="fixture")
                elif mode == "new_body":
                    args = {"payload": {"incident": "INC-43"}}
                elif mode == "defaults":
                    args["action"] = "trigger"
                elif mode == "timeout_change":
                    args["timeout_seconds"] = 20
            step = await service.create_step(
                db, run_id, name, order, {"tool_name": name, "tool_arguments": args}
            )
            try:
                output = await executor.execute_step(db, step, {}, INCIDENT)
            except ToolExecutionError:
                check(step.status, "failed", "failed step status")
            else:
                check(step.status, "completed", "step status")
                receipt = output["tool_result"]
                check(receipt["success"], True, "completed tool")
                check(
                    receipt["output"].get("duplicate", False), order == 2 and not distinct, "reuse"
                )
            check(step.status, "completed" if case["expect"] == "accepted" else "failed", "step")


async def exercise_approval(case, receiver, args):
    """Use fixed model replies. Parsing, planning, review, persistence and execution run normally."""
    mode = case["mode"]
    steps = [
        {"step_name": "notify", "step_order": 1, "tool_name": case["tool"], "tool_arguments": args}
    ]
    if mode == "two_steps":
        steps.append({**steps[0], "step_order": 2, "tool_arguments": {"message": "INC-43"}})

    async def reply(request, api_key=None):
        name = request.tools[0]["function"]["name"]
        result = {
            "classify_workflow": {
                "task_type": "log",
                "route": "default",
                "reasoning": "fixture",
                "suggested_tools": [],
                "confidence": 0.1 if mode == "confidence_only" else 0.95,
            },
            "create_execution_plan": {"steps": steps},
        }[name]
        return llm_service.LLMResponse(
            content="",
            tool_calls=[{"name": name, "input": result}],
            stop_reason="tool_calls",
            usage={},
            latency_ms=0,
        )

    job = orchestrator.OrchestratorInput(
        run_id=case["id"],
        input_type="log",
        raw_input=INCIDENT,
        skip_confidence_check=mode == "confidence_only",
    )
    with patch.object(llm_service, "complete_with_tools", side_effect=reply) as model:
        result = await orchestrator.run_workflow(job)
        check(len(receiver.requests), 0, "requests before approval")
        check(result.status.value, "needs_review", "initial status")
        approved = json.loads(result.final_output)["action_id"]
        if mode != "confidence_only":
            async with session.AsyncSessionFactory() as db:
                queued = await routes.approve_workflow(
                    job.run_id, routes.Approval(action_id=approved), db, "fixture", None
                )
            check(queued.status.value, "queued", "approval response")
            # Intercept the publisher, then let the worker claim the real outbox row.
            published = []
            await outbox.dispatch_pending(publish=lambda **msg: published.append(msg))
            check(len(published), 1, "published jobs")
            result = orchestrator.OrchestratorResult.model_validate(
                await run_job(published[0]["job_id"])
            )
            if mode == "two_steps":
                check(
                    json.loads(result.final_output)["action_id"] != approved, True, "fresh approval"
                )
        check(model.await_count, 2, "scripted calls including resume")
    return result.status.value


async def exercise(case, sessions, receiver):
    args = {
        "webhook": {"payload": {"incident": INCIDENT}},
        "slack_notification": {"message": INCIDENT},
        "pagerduty_incident": {"summary": INCIDENT},
    }[case["tool"]] | case.get("args", {})
    async with sessions() as db:
        await service.create_run(db, case["id"], "log", INCIDENT, 1, user_id="fixture")
    review = case["group"] == "approval"
    if review:
        status = await exercise_approval(case, receiver, args)
    else:
        await exercise_steps(case, sessions, args)
    receiver.verify(case)
    ids = [case["id"], case["id"] + "-2"]
    async with sessions() as db:
        records = (await db.scalars(select(ToolCall).where(ToolCall.run_id.in_(ids)))).all()
        if review:
            run = await service.get_run(db, case["id"])
            check(run.status, status, "persisted review status")
    if not receiver.requests and review:
        check(len(records), 0, "unapproved calls")
        return status
    check(len(records), 2 if case.get("mode") in ("new_run", "new_body") else 1, "receipts")
    check(sum(row.result["attempts"] for row in records), len(receiver.requests), "logged attempts")
    for record in records:
        delivery = record.result["delivery"]
        check(record.tool_name, case["tool"], "receipt tool")
        check(record.success, delivery == "accepted", "persisted success flag")
        check(record.result.get("status_code"), next(iter(receiver.statuses), None), "HTTP status")
        if review:
            check(
                delivery,
                "unknown" if case["expect"] == "failed" else "accepted",
                "approved delivery",
            )
        else:
            check(delivery, case["expect"], "persisted delivery")
    return status if review else records[0].result["delivery"]


async def measure(case, sessions):
    receiver = Receiver(case["events"])
    client = partial(httpx.AsyncClient, transport=httpx.MockTransport(receiver))
    destinations = (
        {k: "" for k in DESTINATIONS} if case.get("mode") == "unconfigured" else DESTINATIONS
    )
    row = {key: case[key] for key in ("id", "group", "tool")}
    with (
        patch.object(httpx, "AsyncClient", client),
        patch.multiple(settings, **destinations),
        patch.object(executor, "asyncio") as clock,
    ):
        clock.sleep = AsyncMock()
        start = perf_counter_ns()
        try:
            row["outcome"] = await exercise(case, sessions, receiver)
            check(row["outcome"], case["expect"], "outcome")
            delays = [item.args[0] for item in clock.sleep.await_args_list]
            expected = [1, 2][: case["attempts"] - 1] if case["group"] == "recovery" else []
            check(delays, expected, "backoff seconds")
            row["passed"] = True
        except Exception as exc:
            row.setdefault("outcome", "error")
            row.update(passed=False, error=f"{type(exc).__name__}: {exc}")
        row["latency_ms"] = round((perf_counter_ns() - start) / 1e6, 3)
        row["attempts"] = len(receiver.requests)
    return row


class MemoryStore(dict):
    async def get(self, key):
        return super().get(key)

    async def set(self, key, value, **kwargs):
        self[key] = value


def summarize(rows):
    def totals(subset):
        return {"passed": sum(row["passed"] for row in subset), "total": len(subset)}

    timings = sorted(row["latency_ms"] for row in rows)
    return {
        **totals(rows),
        "http_attempts": sum(row["attempts"] for row in rows),
        "inference_calls": 0,
        "inference_cost_usd": 0,
        "p50_ms": timings[math.ceil(0.50 * len(rows)) - 1],
        "p95_ms": timings[math.ceil(0.95 * len(rows)) - 1],
        "groups": {
            key: totals([row for row in rows if row["group"] == key])
            for key in sorted({row["group"] for row in rows})
        },
    }


async def run():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        with (
            ExitStack() as stack,
            patch.object(session, "AsyncSessionFactory", sessions),
            patch.object(state_manager, "get_redis", return_value=MemoryStore()),
            patch.multiple(
                settings,
                enable_judge=False,
                enable_safety_check=False,
                enable_semantic_cache=False,
                max_tool_retries=3,
                confidence_threshold=0.65,
                openai_api_key="",
            ),
            patch(
                "socket.socket.connect", side_effect=AssertionError("network disabled")
            ) as network,
        ):
            for tool in (WebhookTool(), SlackNotificationTool(), PagerDutyIncidentTool()):
                stack.enter_context(tool_registry.override(tool.name, tool))
            rows = [await measure(case, sessions) for case in cases()]
            network.assert_not_called()
    finally:
        await engine.dispose()
    return {
        "suite": "delivery-v1",
        "cases_sha256": SUITE_HASH,
        "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version,
        "summary": summarize(rows),
        "cases": rows,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--save", action="store_true", help="Replace the recorded results.json.")
    args = parser.parse_args()
    report = asyncio.run(run())
    print(json.dumps(report["summary"], indent=2))
    for row in report["cases"]:
        if not row["passed"]:
            print(row["id"], row["error"])
    if args.save:
        # One line per scenario keeps diffs readable as timings change.
        prefix = json.dumps({k: v for k, v in report.items() if k != "cases"}, indent=2)
        rows = ",\n".join("    " + json.dumps(row) for row in report["cases"])
        (ROOT / "results.json").write_text(prefix[:-2] + ',\n  "cases": [\n' + rows + "\n  ]\n}\n")
    raise SystemExit(int(report["summary"]["passed"] != report["summary"]["total"]))
