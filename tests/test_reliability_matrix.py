"""Keep the expanded fault matrix reproducible and sensitive to incorrect receipts."""

from unittest.mock import patch

import httpx
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db.models import Base
from app.tools.base import ToolResult
from app.tools.webhook_tool import WebhookTool
from benchmarks.reliability import matrix
from benchmarks.reliability.cases import cases, digest
from benchmarks.reliability.profiles import offline_tools


def test_matrix_is_frozen_and_unique():
    rows = list(cases())
    assert len(rows) == len({row.id for row in rows}) == 200
    assert digest(rows) == matrix.SUITE_HASH


async def test_fault_matrix():
    report = await matrix.run()
    assert not report["failures"], report["failures"]
    assert report["summary"] == {"passed": 200, "total": 200, "mock_http_attempts": 302}


async def test_matrix_detects_false_positive_receipt():
    # Reintroduce the original failure mode at the tool boundary, without a network request.
    case = next(c for c in cases() if c.id == "post/uncertain/ReadTimeout")
    engine = create_async_engine("sqlite+aiosqlite://")
    false_success = ToolResult(
        tool_name="webhook",
        success=True,
        output={"status_code": 200, "delivery": "accepted"},
        latency_ms=0,
    )
    try:
        async with engine.begin() as db:
            await db.run_sync(Base.metadata.create_all)
        with (
            offline_tools(),
            patch.object(WebhookTool, "execute", return_value=false_success),
            patch.object(matrix.state_manager, "append_completed_step"),
            patch.object(httpx, "AsyncClient", side_effect=AssertionError("unexpected request")),
            pytest.raises(AssertionError, match="unexpected successful step"),
        ):
            sessions = async_sessionmaker(engine, expire_on_commit=False)
            await matrix.exercise(case, "mutant", sessions, matrix.Transport(case))
    finally:
        await engine.dispose()
