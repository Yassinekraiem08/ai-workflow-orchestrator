"""Use real SQL transactions across worker sessions, with no network or model traffic."""

import asyncio
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import settings
from app.core import executor
from app.db.models import Base, ToolCall
from app.services import workflow_service
from app.tools.base import tool_registry
from app.tools.delivery import delivery_key
from app.tools.pagerduty_tool import PagerDutyIncidentTool
from app.tools.slack_tool import SlackNotificationTool
from app.tools.webhook_tool import WebhookTool
from app.utils.enums import StepStatus
from app.utils.exceptions import ToolExecutionError

ARGS = {"payload": {"alert": "db", "level": 3}}
URL = "https://hooks.example.invalid/secret-token"


@pytest.fixture
async def sessions(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/calls.sqlite")
    async with engine.begin() as db:
        await db.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(settings, "webhook_url", URL)
    monkeypatch.setattr(settings, "max_tool_retries", 3)
    async with factory() as db:
        await workflow_service.create_run(db, "r", "log", "Error", priority=1)
        for number in (1, 2):
            await workflow_service.create_step(
                db,
                "r",
                "notify",
                number,
                input_data={"tool_name": "webhook", "tool_arguments": ARGS},
            )
    try:
        with tool_registry.override("webhook", WebhookTool()):
            yield factory
    finally:
        await engine.dispose()


@pytest.fixture
def http():
    client_class = httpx.AsyncClient
    handler = AsyncMock()

    def client(**kwargs):
        return client_class(transport=httpx.MockTransport(handler), **kwargs)

    with patch("app.tools.delivery.httpx.AsyncClient", side_effect=client):
        yield handler


async def invoke(db, idx=0, args=ARGS):
    step = (await workflow_service.get_steps(db, "r"))[idx]
    return await executor._execute_tool_with_retries(
        db, "r", step.id, "webhook", args, executor.logger
    )


async def test_recovery_and_replay_in_new_worker(sessions, http):
    http.side_effect = [
        httpx.ConnectError(URL),
        httpx.ConnectTimeout(URL),
        httpx.Response(202, text=URL),
    ]
    with patch("app.core.executor.asyncio.sleep", new_callable=AsyncMock) as sleep:
        async with sessions() as db:
            result = await invoke(db)
        assert [c.args[0] for c in sleep.await_args_list] == [1, 2]
    assert result["success"]
    assert result["output"] == {"status_code": 202, "delivery": "accepted", "attempts": 3}

    async with sessions() as db:
        args = {"method": "POST", "payload": {"level": 3, "alert": "db"}, "timeout_seconds": 9}
        duplicate = await invoke(db, idx=1, args=args)
        assert duplicate["success"] and duplicate["output"]["duplicate"]
        saved = (await db.scalars(select(ToolCall))).one()
        assert saved.success
        assert URL not in str(saved.result) + str(saved.arguments) + str(duplicate)
    assert http.await_count == 3


@pytest.mark.parametrize(
    "effect,outcome",
    [
        (httpx.ReadTimeout(URL), "unknown"),
        (httpx.WriteError(URL), "unknown"),
        (RuntimeError(URL), "unknown"),
        (httpx.Response(503), "rejected"),
        (httpx.Response(307, headers={"location": URL}), "rejected"),
    ],
)
async def test_no_retry_after_possible_send(sessions, http, effect, outcome):
    http.side_effect = [effect]
    async with sessions() as db:
        result = await invoke(db)
        assert not result["success"] and result["output"]["delivery"] == outcome
        if outcome == "unknown":
            assert "status_code" not in result["output"]
        assert URL not in str(result)
    async with sessions() as other:
        duplicate = await invoke(other)
        assert not duplicate["success"] and duplicate["output"]["duplicate"]
        assert duplicate["error"] == result["error"]
    http.assert_awaited_once()


async def test_concurrent_duplicate_cannot_dispatch(sessions, http):
    started, resume = asyncio.Event(), asyncio.Event()

    async def wait_for_receipt(request):
        started.set()
        await resume.wait()
        return httpx.Response(204)

    http.side_effect = wait_for_receipt
    async with sessions() as db, sessions() as concurrent:
        async with asyncio.timeout(10):
            first = asyncio.create_task(invoke(db))
            try:
                await started.wait()
                other = await invoke(concurrent, idx=1)
                assert not other["success"]
                assert other["output"] == {"delivery": "unknown", "duplicate": True}
            finally:
                resume.set()
                receipt = await first
        assert receipt["success"]
    http.assert_awaited_once()


async def test_receipt_commit_failure_does_not_send_twice(sessions, http):
    http.return_value = httpx.Response(200)
    async with sessions() as db:
        commit = db.commit

        async def fail_after_dispatch():
            if http.await_count:
                raise SQLAlchemyError("lost connection")
            await commit()

        with patch.object(db, "commit", side_effect=fail_after_dispatch):
            with pytest.raises(ToolExecutionError, match="Cannot confirm"):
                await invoke(db)

    async with sessions() as other:
        result = await invoke(other)
        assert not result["success"]
        assert result["output"]["delivery"] == "unknown"
    http.assert_awaited_once()


async def test_reservation_failure_prevents_dispatch(sessions, http):
    async with sessions() as db:
        with patch.object(db, "commit", side_effect=SQLAlchemyError("DB offline")):
            with pytest.raises(ToolExecutionError, match="Cannot confirm"):
                await invoke(db)
    http.assert_not_awaited()


async def test_rejected_action_fails_step_without_synthesis(sessions, http):
    http.return_value = httpx.Response(403)
    async with sessions() as db:
        step = (await workflow_service.get_steps(db, "r"))[0]
        with patch.object(executor._executor_agent, "run", new_callable=AsyncMock) as synthesize:
            with pytest.raises(ToolExecutionError, match="HTTP 403"):
                await executor.execute_step(db, step, {}, "Error")
            synthesize.assert_not_awaited()
        await db.refresh(step)
        assert step.status == StepStatus.FAILED and "HTTP 403" in step.error_message
        assert step.output_data["tool_result"]["output"]["delivery"] == "rejected"


@pytest.mark.parametrize(
    "tool,arguments,config,field",
    [
        (WebhookTool(), ARGS, "webhook_url", "url"),
        (SlackNotificationTool(), {"message": "x"}, "slack_webhook_url", "webhook_url"),
        (PagerDutyIncidentTool(), {"summary": "x"}, "pagerduty_routing_key", "routing_key"),
    ],
)
async def test_only_operator_can_set_destinations(
    monkeypatch, http, tool, arguments, config, field
):
    monkeypatch.setattr(settings, config, "")
    missing = await tool.execute(arguments)
    assert not missing.success and missing.output["delivery"] == "not_sent"
    monkeypatch.setattr(settings, config, URL)
    supplied = await tool.execute({**arguments, field: "https://unauthorized.invalid"})
    assert not supplied.success and supplied.output["delivery"] == "not_sent"
    http.assert_not_awaited()


def test_action_identity_is_scoped_to_run_target_and_payload(monkeypatch):
    monkeypatch.setattr(settings, "webhook_url", URL)
    original = delivery_key("r", "webhook", ARGS)
    assert original != delivery_key("other", "webhook", ARGS)
    assert original != delivery_key("r", "webhook", {"payload": {"alert": "disk"}})
    monkeypatch.setattr(settings, "webhook_url", URL + "-changed")
    assert original != delivery_key("r", "webhook", ARGS)
