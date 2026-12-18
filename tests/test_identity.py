"""HTTP ownership checks with the real auth and persistence code, without a worker."""
import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import settings
from app.db.models import Base
from app.db.session import get_db
from app.main import app
from app.services import auth_service, workflow_service
from app.utils.enums import RunStatus

FIRST = "same-first"
SECOND = "same-second"


@pytest.fixture
async def api(monkeypatch):
    monkeypatch.setattr(settings, "api_keys", f"{FIRST},{SECOND}")
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def session():
        async with sessions() as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_db, session)
    try:
        with patch("app.workers.tasks.execute_workflow_task") as job:
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                yield client, sessions, job
    finally:
        await engine.dispose()


async def _bearer(client, key):
    token = await client.post("/auth/token", headers={"X-API-Key": key})
    assert token.status_code == 200
    return {"Authorization": "Bearer " + token.json()["access_token"]}


@pytest.mark.parametrize("submit_by_token", [True, False])
async def test_same_owner_across_auth_methods_and_read_only_status(api, submit_by_token):
    client, sessions, job = api
    auth = {"X-API-Key": FIRST}
    bearer = await _bearer(client, FIRST)
    create, read = (bearer, auth) if submit_by_token else (auth, bearer)
    result = await client.post(
        "/workflows/submit", headers=create, json={"input_type": "log", "raw_input": "ERROR"}
    )
    assert result.status_code == 202
    job.apply_async.assert_not_called()
    assert FIRST not in result.text
    run_id = result.json()["run_id"]
    async with sessions() as db:
        run = await workflow_service.get_run(db, run_id)
        assert run.user_id == auth_service.identity_for_key(FIRST)
        await workflow_service.update_run_status(db, run_id, RunStatus.NEEDS_REVIEW)
    with patch("app.api.routes_runs.state_manager.get_status", return_value=RunStatus.RUNNING):
        status = await client.get(f"/workflows/{run_id}", headers=read)
        assert status.status_code == 200
        assert status.json()["status"] == "needs_review"
    queue = await client.get("/workflows/review-queue", headers=read)
    assert [r["run_id"] for r in queue.json()] == [run_id]
    steps = await client.get(f"/workflows/{run_id}/steps", headers=read)
    assert steps.json() == {"run_id": run_id, "steps": []}


async def test_other_owner_or_ambiguous_legacy_run_is_inaccessible(api):
    client, sessions, job = api
    bearer = await _bearer(client, FIRST)
    owners = [auth_service.identity_for_key(SECOND), "same****", FIRST, None]
    async with sessions() as db:
        for i, owner in enumerate(owners):
            run = await workflow_service.create_run(db, f"run_{i}", "log", "ERROR", 3, owner)
            await workflow_service.update_run_status(db, run.id, RunStatus.NEEDS_REVIEW)
    queue = await client.get("/workflows/review-queue", headers=bearer)
    assert queue.json() == []
    with patch("app.api.routes_runs.state_manager.get_status", new_callable=AsyncMock) as redis:
        for i in range(len(owners)):
            for suffix in ["", "/steps", "/stream", "/approve", "/retry"]:
                method = "POST" if suffix in ("/approve", "/retry") else "GET"
                response = await client.request(method, f"/workflows/run_{i}{suffix}", headers=bearer)
                assert response.status_code == 404, (suffix, response.text)
        redis.assert_not_awaited()
    job.apply_async.assert_not_called()


@pytest.mark.parametrize("offline", [True, False])
async def test_stream_reports_dead_letter_even_if_redis_is_stale_or_down(api, monkeypatch, offline):
    from app.db import session

    client, sessions, _ = api
    monkeypatch.setattr(session, "AsyncSessionFactory", sessions)
    async with sessions() as db:
        run = await workflow_service.create_run(
            db, "interrupted", "log", "synthetic", 1, auth_service.identity_for_key(FIRST)
        )
        await workflow_service.update_run_status(db, run.id, RunStatus.DEAD_LETTER)
    with (
        patch("app.api.routes_runs.state_manager.get_status", return_value=RunStatus.RUNNING),
        patch("app.api.routes_runs.state_manager.get_context", new_callable=AsyncMock) as context,
    ):
        if offline:
            context.side_effect = ConnectionError("offline")
        else:
            context.return_value = {"completed_steps": [{"step_name": "inspect"}]}
        async with asyncio.timeout(3):
            response = await client.get("/workflows/interrupted/stream", headers={"X-API-Key": FIRST})
    assert 'event: done\ndata: {"status": "dead_letter"}' in response.text
    assert ("event: step_completed" in response.text) is not offline
