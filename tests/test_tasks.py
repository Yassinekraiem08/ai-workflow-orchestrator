"""The broker carries a stable ID only. Each prefork process reuses one loop."""

import asyncio
from unittest.mock import AsyncMock, patch

from app.services import outbox
from app.workers import tasks


def test_broker_message_contains_no_run_input_or_credentials():
    with patch.object(tasks.execute_workflow_task, "apply_async") as send:
        outbox._publish("opaque", 3)
    send.assert_called_once_with(
        kwargs={"job_id": "opaque"}, task_id="opaque", priority=3, retry=False
    )


def test_task_reuses_loop_and_does_not_return_run_content():
    loops = []

    async def run(job_id):
        loops.append(asyncio.get_running_loop())
        return {"status": "completed", "final_output": "sensitive"}

    with (
        patch.object(tasks, "run_job", run),
        patch.object(tasks, "_runner", None),
        patch.object(tasks.session.engine.__class__, "dispose", AsyncMock()),
    ):
        try:
            for job_id in ("a", "b"):
                assert tasks.execute_workflow_task.run(job_id) == {
                    "job_id": job_id,
                    "status": "completed",
                }
            assert loops[0] is loops[1]
        finally:
            tasks.close_loop()
    assert loops[0].is_closed()
