"""Opt in with RUN_POSTGRES_TESTS=1 after installing pgserver==0.1.4."""

import asyncio
import os
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.config import settings
from app.core import executor
from app.db.models import ToolCall
from app.services import workflow_service
from app.tools.base import tool_registry
from app.tools.webhook_tool import WebhookTool
from benchmarks.reliability.postgres import temporary_postgres


@pytest.fixture
async def postgres():
    """Create a private cluster. Never use DATABASE_URL, a system service or a shared DB."""
    if os.getenv("RUN_POSTGRES_TESTS") != "1":
        pytest.skip("Set RUN_POSTGRES_TESTS=1 to start temporary PostgreSQL")
    pytest.importorskip("pgserver")
    async with temporary_postgres() as engine:
        yield async_sessionmaker(engine, expire_on_commit=False)


async def test_two_postgres_sessions_racing_for_one_notification(postgres, monkeypatch):
    monkeypatch.setattr(settings, "webhook_url", "https://hooks.example.invalid/alert")
    async with postgres() as db:
        await workflow_service.create_run(db, "r", "log", "Error", priority=1)
        first = await workflow_service.create_step(db, "r", "alert", 1)
        second = await workflow_service.create_step(db, "r", "alert", 2)

    release = asyncio.Event()

    async def delayed_receipt(*args, **kwargs):
        await release.wait()
        return httpx.Response(202)

    async def dispatch(db, step):
        return await executor._execute_tool_with_retries(
            db, "r", step.id, "webhook", {"payload": {"incident": 19}}, executor.logger
        )

    send = AsyncMock(side_effect=delayed_receipt)
    client = httpx.AsyncClient

    def offline(**kwargs):
        return client(transport=httpx.MockTransport(send), **kwargs)

    with (
        tool_registry.override("webhook", WebhookTool()),
        patch.object(httpx, "AsyncClient", side_effect=offline),
    ):
        async with postgres() as a, postgres() as b, asyncio.timeout(10):
            pid = text("SELECT pg_backend_pid()")
            assert await a.scalar(pid) != await b.scalar(pid)
            tasks = [
                asyncio.create_task(dispatch(a, first)),
                asyncio.create_task(dispatch(b, second)),
            ]
            try:
                done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                assert len(done) == len(pending) == 1
                loser = done.pop().result()
                assert not loser["success"]
                assert loser["output"] == {"delivery": "unknown", "duplicate": True}
            finally:
                release.set()
                results = await asyncio.gather(*tasks)
            assert sum(result["success"] for result in results) == 1

        async with postgres() as db:
            replay = await dispatch(db, first)
            assert replay["success"] and replay["output"]["duplicate"]
            receipt = (await db.scalars(select(ToolCall))).one()
            assert receipt.success and receipt.result["status_code"] == 202
        send.assert_awaited_once()
