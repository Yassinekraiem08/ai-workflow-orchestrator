"""Opt in with RUN_POSTGRES_TESTS=1 after installing pgserver==0.1.4."""

import asyncio
import os
import secrets
import shutil
import socket
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from sqlalchemy import URL, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import settings
from app.core import executor
from app.db.models import Base, ToolCall
from app.services import workflow_service
from app.tools.base import tool_registry
from app.tools.webhook_tool import WebhookTool


@pytest.fixture
async def postgres(tmp_path):
    """Create a private cluster. Never use DATABASE_URL, a system service or a shared DB."""
    if os.getenv("RUN_POSTGRES_TESTS") != "1":
        pytest.skip("Set RUN_POSTGRES_TESTS=1 to start temporary PostgreSQL")
    pgserver = pytest.importorskip("pgserver")
    data = tmp_path / "data"
    password = secrets.token_urlsafe(32)
    pwfile = tmp_path / "password"
    pwfile.write_text(password)
    try:
        pgserver.initdb(
            [
                "--no-locale",
                "--encoding=UTF8",
                "--auth-local=reject",
                "--auth-host=scram-sha-256",
                "--pwfile",
                str(pwfile),
                "-U",
                "postgres",
            ],
            pgdata=data,
        )
    finally:
        pwfile.unlink()

    host = "127.0.0.1"
    with socket.socket() as sock:
        sock.bind((host, 0))
        port = sock.getsockname()[1]
    url = URL.create("postgresql+asyncpg", "postgres", password, host, port, "postgres")
    engine = create_async_engine(url)
    try:
        pgserver.pg_ctl(
            ["-w", "-l", str(tmp_path / "log"), "-o", f'-k "" -h {host} -p {port}', "start"],
            pgdata=data,
        )
        async with engine.begin() as db:
            await db.run_sync(Base.metadata.create_all)
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()
        if (data / "postmaster.pid").exists():
            pgserver.pg_ctl(["-w", "-m", "fast", "stop"], pgdata=data)
        shutil.rmtree(data)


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
