"""Exercise review, durable resume and stale approvals through the HTTP API."""
import json
from unittest.mock import AsyncMock, Mock

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.agents.base_agent import AgentResult
from app.api import routes_workflows
from app.config import settings
from app.core import orchestrator as flow
from app.db import session
from app.db.models import Base
from app.main import app
from app.services import workflow_service
from app.utils.enums import RunStatus


def agent_result(**output):
    return AgentResult(
        agent_name="stub", raw_response="", parsed_output=output, tokens_in=0, tokens_out=0, latency_ms=0
    )


def notification(order=1):
    return {
        "step_name": "notify", "step_order": order,
        "tool_name": "webhook", "tool_arguments": {"payload": {"incident": 42}},
    }


@pytest.fixture
async def api(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(session, "AsyncSessionFactory", sessions)
    monkeypatch.setattr(settings, "api_keys", "test-runner")
    monkeypatch.setattr(settings, "webhook_url", "https://example.invalid/events")
    monkeypatch.setattr(settings, "enable_safety_check", False)
    monkeypatch.setattr(settings, "enable_judge", False)
    monkeypatch.setattr(settings, "enable_semantic_cache", False)
    for name in ("set_status", "get_context", "update_context"):
        monkeypatch.setattr(flow.state_manager, name, AsyncMock(return_value={}))
    monkeypatch.setattr(flow._classifier, "run", AsyncMock(return_value=agent_result(confidence=.95)))
    monkeypatch.setattr(flow._planner, "run", AsyncMock(return_value=agent_result(steps=[notification()])))

    async def record_step(db, step, **_):
        output = {
            "summary": step.step_name,
            "needs_replan": step.step_name == "inspect",
            "tool_result": {"success": True},
        }
        await workflow_service.complete_step(db, step.id, output)
        return output

    monkeypatch.setattr(flow.executor, "execute_step", AsyncMock(side_effect=record_step))
    job = Mock()
    monkeypatch.setattr(routes_workflows.execute_workflow_task, "apply_async", job)
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test", headers={"X-API-Key": "test-runner"}
        ) as client:
            result = await client.post("/workflows/submit", json={"input_type": "log", "raw_input": "ERROR"})
            assert result.status_code == 202
            yield client, job, "/workflows/" + result.json()["run_id"]
    finally:
        await engine.dispose()


async def worker(job):
    return await flow.run_workflow(flow.OrchestratorInput(**job.call_args.kwargs["kwargs"]))


async def test_approval_bound_to_injected_step_and_cannot_be_reused(api):
    client, job, path = api
    flow._planner.run.return_value = agent_result(steps=[
        {"step_name": "inspect", "step_order": 1}, notification(2)
    ])
    # Even two identical actions need separate reviews when their step IDs differ.
    replan = agent_result(should_replan=True, new_steps=[notification()])
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(flow._replanner, "run", AsyncMock(return_value=replan))
        result = await worker(job)
    assert result.status == RunStatus.NEEDS_REVIEW and result.steps_completed == 1
    review = json.loads((await client.get(path)).json()["final_output"])
    steps = (await client.get(path + "/steps")).json()["steps"]
    assert steps[2]["step_id"] == review["step_id"]
    assert steps[2]["input_data"]["tool_arguments"] == notification()["tool_arguments"]
    approve = path + "/approve"
    assert (await client.post(approve)).status_code == 409
    assert (await client.post(approve, json={"action_id": "a" * 64})).status_code == 409
    body = {"action_id": review["action_id"]}
    assert (await client.post(approve, json=body)).status_code == 202
    assert (await client.post(approve, json=body)).status_code == 409
    next_result = await worker(job)
    assert next_result.status == RunStatus.NEEDS_REVIEW
    second = json.loads(next_result.final_output)
    assert second["step_id"] == steps[1]["step_id"]
    assert (await client.post(approve, json=body)).status_code == 409
    # A stale task cannot consume, replace or cancel the newer checkpoint.
    assert (await worker(job)).status == RunStatus.FAILED
    assert (await client.post(approve, json={"action_id": second["action_id"]})).status_code == 202
    final = await worker(job)
    assert final.status == RunStatus.COMPLETED and final.steps_completed == 3
    assert final.replan_count == 1
    assert final.final_output == "[inspect] inspect\n\n[notify] notify\n\n[notify] notify"
    flow._planner.run.assert_awaited_once()
    assert flow.executor.execute_step.await_count == 3


async def test_confidence_approval_cannot_send_and_changed_destination_is_rejected(api, monkeypatch):
    client, job, path = api
    flow._classifier.run.return_value = agent_result(confidence=.1)
    assert (await worker(job)).status == RunStatus.NEEDS_REVIEW
    assert (await client.post(path + "/approve")).status_code == 202
    result = await worker(job)
    assert result.status == RunStatus.NEEDS_REVIEW
    body = {"action_id": json.loads(result.final_output)["action_id"]}
    job.side_effect = ConnectionError("broker down")
    assert (await client.post(path + "/approve", json=body)).status_code == 503
    # Even a delayed copy of the failed broker message cannot authorize delivery.
    assert (await worker(job)).status == RunStatus.FAILED
    assert (await client.get(path)).json()["status"] == "needs_review"
    job.side_effect = None
    assert (await client.post(path + "/approve", json=body)).status_code == 202
    monkeypatch.setattr(settings, "webhook_url", "https://example.invalid/changed")
    assert (await worker(job)).status == RunStatus.FAILED
    flow.executor.execute_step.assert_not_awaited()


async def test_reject_planner_supplied_destination_before_persisting(api):
    client, job, path = api
    step = notification()
    step["tool_arguments"]["url"] = "https://example.invalid/not-approved"
    flow._planner.run.return_value = agent_result(steps=[step])
    result = await worker(job)
    assert result.status == RunStatus.FAILED
    assert "not-approved" not in result.error
    assert (await client.get(path + "/steps")).json()["steps"] == []
    flow.executor.execute_step.assert_not_awaited()
