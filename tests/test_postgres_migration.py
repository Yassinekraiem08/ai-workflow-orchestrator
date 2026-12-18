"""Exercise the deployed migration chain rather than Base.metadata.create_all."""

import os

import pytest
from sqlalchemy import inspect, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from alembic import command
from alembic.config import Config
from app.api.routes_workflows import submit_workflow
from app.db.models import WorkflowOutbox, WorkflowRun
from app.db.schemas import WorkflowSubmitRequest
from app.services import outbox
from app.utils.enums import RunStatus
from benchmarks.reliability.postgres import postgres_url


@pytest.mark.asyncio
async def test_postgres_upgrade_submission_and_downgrade():
    if os.getenv("RUN_POSTGRES_TESTS") != "1":
        pytest.skip("Use RUN_POSTGRES_TESTS=1 for the isolated PostgreSQL test")
    pytest.importorskip("pgserver")

    def migrate(connection, action, revision):
        cfg = Config("alembic.ini")
        cfg.attributes["connection"] = connection
        action(cfg, revision)
        return set(inspect(connection).get_table_names())

    with postgres_url() as url:
        engine = create_async_engine(url)
        try:
            async with engine.begin() as db:
                tables = await db.run_sync(migrate, command.upgrade, "head")
                assert "workflow_outbox" in tables
            sessions = async_sessionmaker(engine, expire_on_commit=False)
            async with sessions() as db:
                response = await submit_workflow(
                    WorkflowSubmitRequest(input_type="log", raw_input="WARN queue slow"),
                    db=db,
                    user_id="test-owner",
                    x_openai_key=None,
                )
            messages = []
            await outbox.dispatch_pending(sessions, publish=lambda **kw: messages.append(kw))
            assert len(messages) == 1
            async with sessions() as db:
                lease, job, run = await outbox.claim(db, messages[0]["job_id"])
                assert lease.run_id == response.run_id == job.run_id
                assert run.user_id == "test-owner"
                await outbox.finish(db, lease, RunStatus.COMPLETED, "ok")
            async with sessions() as db:
                assert await db.scalar(select(WorkflowRun.final_output)) == "ok"
                assert await db.scalar(select(WorkflowOutbox.state)) == "done"
            async with engine.begin() as db:
                tables = await db.run_sync(migrate, command.downgrade, "b2c3d4e5f6a1")
                assert "workflow_outbox" not in tables
                assert "workflow_runs" in tables
                assert await db.scalar(select(WorkflowRun.final_output)) == "ok"
        finally:
            await engine.dispose()
