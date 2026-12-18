"""Run the deterministic fault matrix against the executor and review gate."""

import argparse
import asyncio
import json
import platform
import sqlite3
from collections import Counter
from functools import partial
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import httpx
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import routes_workflows as routes
from app.config import settings
from app.core import executor, orchestrator, state_manager
from app.db import session
from app.db.models import Base, ToolCall, WorkflowOutbox
from app.services import llm_service, outbox
from app.services import workflow_service as service
from app.utils.exceptions import ToolExecutionError
from app.utils.helpers import utcnow
from app.workers.tasks import run_job
from benchmarks.reliability.cases import cases, digest
from benchmarks.reliability.profiles import DESTINATIONS, TOOLS, arguments, offline_tools, receipt
from benchmarks.run import MemoryStore, check

SUITE_HASH = "69c99c361a3f11c672411da883594d09f5fbffe1bab19722cb752e3b44246caa"


class Transport:
    def __init__(self, case):
        self.case = case
        self.requests = []
        self.status = None

    def __call__(self, request):
        self.requests.append(request)
        event = self.case.events[len(self.requests) - 1]
        if self.case.group == "ack":
            response = httpx.Response(200 if self.case.profile == "slack" else 202, text=event)
        elif event == "ack":
            response = receipt(self.case.profile)
        elif isinstance(event, int):
            response = httpx.Response(event, headers={"Location": "https://elsewhere.invalid/"})
        else:
            raise getattr(httpx, event)("injected", request=request)
        self.status = response.status_code
        return response

    def verify(self):
        profile = self.case.profile
        check(len(self.requests), len(self.case.events), "HTTP attempts")
        for request in self.requests:
            check(request.method, "GET" if profile == "get" else "POST", "HTTP method")
            if profile in ("post", "get"):
                check(str(request.url).split("?")[0], DESTINATIONS["webhook_url"], "URL")
                payload = (
                    dict(request.url.params) if profile == "get" else json.loads(request.content)
                )
                check(payload, self.case.args["payload"], "webhook payload")
            elif profile == "slack":
                check(str(request.url), DESTINATIONS["slack_webhook_url"], "Slack URL")
                block = json.loads(request.content)["attachments"][0]
                check(block["text"], self.case.args["message"], "Slack message")
                check(block["title"], self.case.args["title"], "Slack title")
            else:
                check(str(request.url), "https://events.pagerduty.com/v2/enqueue", "PagerDuty URL")
                body = json.loads(request.content)
                check(body["event_action"], profile, "incident action")
                check(body["dedup_key"], self.case.args["dedup_key"], "incident key")
                check(body["routing_key"], DESTINATIONS["pagerduty_routing_key"], "routing key")


async def review(case, sessions, step, transport):
    # Start at a persisted plan. Classifier and planner quality are outside this suite.
    job = orchestrator.OrchestratorInput(run_id=step.run_id, input_type="log", raw_input="Error")
    async with sessions() as db:
        paused = await orchestrator._execute_steps(db, job, [step], executor.logger, utcnow())
    check(paused.status, "needs_review", "pre-approval status")
    check(len(transport.requests), 0, "requests before approval")
    owner = "other" if case.name == "other-owner" else "fixture"
    action = json.loads(paused.final_output)["action_id"]
    approval = routes.Approval(action_id="0" * 64 if case.name == "wrong-id" else action)
    if case.name == "missing-id":
        approval = None

    async with sessions() as db:
        try:
            await routes.approve_workflow(job.run_id, approval, db, owner, None)
        except HTTPException as exc:
            check(exc.status_code, 404 if owner == "other" else 409, "rejected approval")
            check(case.expected, "needs_review", "unexpected refusal")
            check(
                await db.scalar(select(WorkflowOutbox).where(WorkflowOutbox.run_id == job.run_id)),
                None,
                "blocked job",
            )
            return
        check(case.expected == "needs_review", False, "unexpected approval")
        if case.name == "edited-args":
            stored = (await service.get_steps(db, job.run_id))[0]
            stored.input_data = {
                **stored.input_data,
                "tool_arguments": arguments(case.profile, "INC-48"),
            }
            await db.commit()

    publish = Mock()
    await outbox.dispatch_pending(limit=1, publish=publish)
    publish.assert_called_once()
    job_id = publish.call_args.kwargs["job_id"]
    targets = (
        {name: value + "-rotated" for name, value in DESTINATIONS.items()}
        if case.name == "changed-target"
        else {}
    )
    with patch.multiple(settings, **(targets or DESTINATIONS)):
        result = await run_job(job_id)
    check(result["status"], case.expected, "worker status")
    if case.expected == "failed":
        check(
            "Reviewed action changed" in (result.get("error") or ""), True, "approval invalidation"
        )
    check((await run_job(job_id))["status"], "ignored", "duplicate job")


async def exercise(case, run_id, sessions, transport):
    tool = TOOLS[case.profile]
    data = {"tool_name": tool, "tool_arguments": case.args}
    async with sessions() as db:
        await service.create_run(db, run_id, "log", "Error", 1, user_id="fixture")
        step = await service.create_step(db, run_id, "notify", 1, data)
        if case.group != "approval":
            try:
                await executor.execute_step(db, step, {}, "Error")
            except ToolExecutionError:
                check(case.expected == "accepted", False, "unexpected tool error")
            else:
                check(case.expected, "accepted", "unexpected successful step")
    if case.group == "approval":
        await review(case, sessions, step, transport)

    transport.verify()
    async with sessions() as db:
        records = (await db.scalars(select(ToolCall).where(ToolCall.run_id == run_id))).all()
        stored = (await service.get_steps(db, run_id))[0]
        if case.group == "approval":
            check((await service.get_run(db, run_id)).status, case.expected, "persisted run")
            if case.expected != "completed":
                check(len(records), 0, "unauthorized receipt")
                check(stored.status, "pending", "unauthorized tool executed")
                return
        expected = "accepted" if case.expected == "completed" else case.expected
        check(len(records), 1, "receipt count")
        record = records[0]
        check(record.success, expected == "accepted", "success flag")
        check(record.result.get("status_code"), transport.status, "HTTP status")
        check(record.result["attempts"], len(case.events), "persisted attempts")
        check(record.result["delivery"], expected, "persisted delivery")
        check(stored.status, "completed" if record.success else "failed", "persisted step")
        check(stored.output_data["tool_result"]["output"]["delivery"], expected, "step receipt")


async def run():
    matrix = list(cases())
    check(digest(matrix), SUITE_HASH, "fixture digest")
    engine = create_async_engine("sqlite+aiosqlite://")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    groups = {name: Counter(passed=0) for name in sorted({c.group for c in matrix})}
    failures = {}
    try:
        async with engine.begin() as db:
            await db.run_sync(Base.metadata.create_all)
        with (
            offline_tools(),
            patch.object(session, "AsyncSessionFactory", sessions),
            patch.object(state_manager, "get_redis", return_value=MemoryStore()),
            patch.multiple(settings, enable_judge=False, enable_semantic_cache=False),
            patch.object(
                llm_service, "complete_with_tools", side_effect=AssertionError("model disabled")
            ) as model,
            patch(
                "socket.socket.connect", side_effect=AssertionError("network disabled")
            ) as network,
        ):
            for i, case in enumerate(matrix):
                row = groups[case.group]
                row["total"] += 1
                transport = Transport(case)
                client = partial(httpx.AsyncClient, transport=httpx.MockTransport(transport))
                with (
                    patch.object(httpx, "AsyncClient", client),
                    patch.object(settings, "max_tool_retries", case.limit),
                    patch.object(executor, "asyncio") as clock,
                ):
                    clock.sleep = AsyncMock()
                    try:
                        await exercise(case, f"matrix-{i}", sessions, transport)
                        delays = [item.args[0] for item in clock.sleep.await_args_list]
                        check(
                            delays, [1, 2, 4, 8][: max(0, len(case.events) - 1)], "retry schedule"
                        )
                        row["passed"] += 1
                    except Exception as exc:
                        failures[case.id] = f"{type(exc).__name__}: {exc}"
                    row["mock_http_attempts"] += len(transport.requests)
            network.assert_not_called()
            model.assert_not_called()
    finally:
        await engine.dispose()
    return {
        "suite": "fault-matrix-v1",
        "cases_sha256": SUITE_HASH,
        "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version,
        "transport": "httpx.MockTransport",
        "inference_calls": 0,
        "summary": sum(groups.values(), Counter()),
        "groups": groups,
        "profiles": Counter(c.profile for c in matrix),
        "expected": Counter(c.expected for c in matrix),
        "failures": failures,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--save", action="store_true", help="Replace matrix.json")
    args = parser.parse_args()
    report = asyncio.run(run())
    output = json.dumps(report, indent=2) + "\n"
    if args.save:
        Path(__file__).with_name("matrix.json").write_text(output)
    print(output, end="")
    raise SystemExit(int(bool(report["failures"])))
