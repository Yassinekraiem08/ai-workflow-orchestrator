"""The published delivery suite must rerun and catch the historical false-positive bug."""

import json

import pytest

from app.tools.webhook_tool import WebhookTool
from benchmarks import run, timeout_probe


@pytest.mark.asyncio
async def test_published_outcomes_reproduce():
    saved = json.loads((run.ROOT / "results.json").read_text())
    fresh = await run.run()
    assert fresh["cases_sha256"] == saved["cases_sha256"]
    assert fresh["summary"]["passed"] == fresh["summary"]["total"] == 50, [
        row for row in fresh["cases"] if not row["passed"]
    ]
    assert len({row["id"] for row in fresh["cases"]}) == 50
    assert run.summarize(saved["cases"]) == saved["summary"]
    for actual, recorded in zip(fresh["cases"], saved["cases"], strict=True):
        assert actual.pop("latency_ms") > 0
        assert recorded.pop("latency_ms") > 0
        assert actual == recorded


@pytest.mark.asyncio
async def test_scoring_rejects_invented_receipts(monkeypatch):
    case = next(case for case in run.cases() if case["id"] == "hook-receipt-lost")
    original = WebhookTool.execute

    async def false_success(self, arguments):
        result = await original(self, arguments)
        result.success = True
        result.error = None
        result.output = {"delivery": "accepted", "status_code": 200}
        return result

    monkeypatch.setattr(WebhookTool, "execute", false_success)
    monkeypatch.setattr(run, "cases", lambda: [case])
    report = await run.run()
    assert report["summary"]["http_attempts"] == 1
    assert report["summary"]["passed"] == 0
    assert "expected 'failed'" in report["cases"][0]["error"]


@pytest.mark.asyncio
async def test_timeout_has_no_http_receipt(monkeypatch):
    monkeypatch.setattr(timeout_probe.settings, "webhook_url", "")
    assert await timeout_probe.probe() == {
        "fault": "ReadTimeout",
        "attempts": 1,
        "reported_success": False,
        "reported_status_code": None,
        "delivery": "unknown",
    }
