"""Fault injection hooks, installed only in a single disposable child process."""

import asyncio
import os
import signal
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from celery.signals import after_task_publish, before_task_publish, task_postrun, task_prerun
from celery.worker import state


def record(event):
    # Outside the SQL transaction so a rollback cannot erase evidence of an attempt.
    with Path(os.environ["CRASH_EVENTS"]).open("a") as stream:
        print(event, file=stream)


def crash():
    # No finally blocks or Celery shutdown handlers. Only ever target this subprocess.
    os.kill(os.getpid(), signal.SIGKILL)


def publisher(mode):
    from app.services.outbox import dispatch_pending

    @before_task_publish.connect(weak=False)
    def reserved(**kwargs):
        record("publishing")
        if mode == "crash-before":
            crash()

    @after_task_publish.connect(weak=False)
    def published(**kwargs):
        record("published")
        if mode == "crash-after":
            crash()

    asyncio.run(dispatch_pending())


def worker(mode, expected):
    from app.agents.base_agent import AgentResult
    from app.core import executor, orchestrator
    from app.workers.celery_app import celery_app

    @task_prerun.connect(weak=False)
    def received(**kwargs):
        record("received")

    @task_postrun.connect(weak=False)
    def finished(retval=None, **kwargs):
        nonlocal expected
        record("returned_" + retval["status"])
        expected -= 1
        if not expected:
            state.should_stop = 0

    def fixed(**output):
        return AgentResult(
            agent_name="fixture",
            parsed_output=output,
            raw_response="",
            tokens_in=0,
            tokens_out=0,
            latency_ms=0,
        )

    async def classify(*args, **kwargs):
        record("classified")
        if mode == "crash-worker":
            crash()
        return fixed(confidence=0.99)

    async def plan(context, **kwargs):
        if context["raw_input"] == "notify":
            step = {
                "step_name": "notify",
                "tool_name": "webhook",
                "tool_arguments": {"payload": {"incident": 42}},
            }
        else:
            step = {
                "step_name": "inspect",
                "tool_name": "log_analysis",
                "tool_arguments": {"log_content": "ERROR timeout"},
            }
        return fixed(steps=[{"step_order": 1, **step}])

    async def receiver(request):
        if request.url != "https://example.invalid/events":
            raise AssertionError("Unexpected transport")
        record("receiver")
        if mode == "crash-receiver":
            crash()
        return httpx.Response(202)

    client = httpx.AsyncClient
    with (
        patch.object(orchestrator._classifier, "run", classify),
        patch.object(orchestrator._planner, "run", plan),
        patch.object(
            executor._executor_agent, "run", AsyncMock(return_value=fixed(summary="checked"))
        ),
        patch.object(
            httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(receiver), **kw)
        ),
    ):
        celery_app.worker_main(
            [
                "worker",
                "-Q",
                "workflows",
                "--pool=solo",
                "--concurrency=1",
                "--without-mingle",
                "--without-gossip",
                "--without-heartbeat",
                "--loglevel=WARNING",
            ]
        )


if __name__ == "__main__":
    if os.environ.get("CRASH_PARENT") != str(os.getppid()):
        raise SystemExit("Run via python -m benchmarks.crash")
    mode = sys.argv[1]
    if mode in ("publish", "crash-before", "crash-after"):
        publisher(mode)
    else:
        worker(mode, int(sys.argv[2]))
