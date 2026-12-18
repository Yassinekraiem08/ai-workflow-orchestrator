"""Small negative controls for the offline reconciliation behind load_tests/scale.py."""

from datetime import UTC, datetime

import pytest

from load_tests.scale import (
    Submission,
    arrival_ns,
    latencies,
    pacing_summary,
    percentile,
    reconcile,
    wait_until,
)


@pytest.fixture
def capture():
    return {
        "jobs": 2,
        "start_ns": 0,
        "requests": [
            Submission(1, 0, 1_000_000, "202", "a"),
            Submission(2, 0, 2_000_000, "202", "b"),
        ],
        "peak": 2,
        "samples": [
            {"queued": 1, "broker_depth": 1, "unacked": 1},
            {"queued": 0, "broker_depth": 0, "unacked": 0},
        ],
        "records": [
            {
                "id": name,
                "status": "completed",
                "final_output": f"error:{index}",
                "updated_at": datetime.fromtimestamp((index + 2) / 1000, UTC),
            }
            for index, name in enumerate(["a", "b"], start=1)
        ],
        "starts": ["a 2000000 11", "b 3000000 12"],
        "dispatch": {"done": 2},
    }


def test_nearest_rank():
    assert percentile([], 95) is None
    assert latencies([30, 10, 20, 40]) == {"p50_ms": 20, "p95_ms": 40, "p99_ms": 40}
    assert percentile(list(range(100, 0, -1)), 95) == 95


def test_accepted_and_completed_are_separate(capture):
    report, workers = reconcile(**capture)
    assert report["passed"] and workers == 2
    assert "pacing" not in report
    assert report["api"]["p95_ms"] == 2
    assert report["submit_to_result"]["p95_ms"] == 4
    assert report["drain_s"] == 0.002
    assert report["accepted_per_s"] == 1000
    assert report["completed_per_s"] == 500
    capture["records"].pop()
    report, _ = reconcile(**capture)
    assert report["missing_completions"] == 1
    assert report["accepted_unique"] == 2
    assert not report["passed"]


def test_duplicate_worker_start_survives_ledger_overwrite(capture):
    capture["starts"].append("a 4000000 13")
    report, _ = reconcile(**capture)
    assert report["duplicate_executions"] == 1
    assert not report["passed"]


def test_two_clients_cannot_share_run_id(capture):
    capture["requests"][1] = capture["requests"][1]._replace(run_id="a")
    report, _ = reconcile(**capture)
    assert report["duplicate_run_ids"] == report["unexpected_runs"] == 1
    assert not report["passed"]


def test_completed_with_wrong_payload(capture):
    capture["records"][1]["final_output"] = "error:1"
    report, _ = reconcile(**capture)
    assert report["wrong_output"] == 1
    assert not report["passed"]


@pytest.mark.parametrize("field", ["broker_depth", "unacked"])
def test_leftover_work_is_a_failure(capture, field):
    capture["samples"][-1][field] = 1
    report, _ = reconcile(**capture)
    assert not report["passed"]


def test_outbox_record_required_in_revised_stack(capture):
    capture["dispatch"] = {"done": 1, "pending": 1}
    report, _ = reconcile(**capture)
    assert not report["passed"]
    capture["dispatch"] = None
    legacy, _ = reconcile(**capture)
    assert legacy["passed"]


def test_spacing_is_global_and_does_not_accumulate_rounding():
    assert [arrival_ns(123, i, 50) for i in range(4)] == [
        123,
        20_000_123,
        40_000_123,
        60_000_123,
    ]
    assert arrival_ns(7, 3_000, 3) == 1_000_000_000_007


@pytest.mark.asyncio
async def test_late_client_catches_up_without_moving_the_next_deadline():
    now = 45_000_000
    sleeps = []

    async def sleep(seconds):
        nonlocal now
        sleeps.append(seconds)
        now += round(seconds * 1e9)

    for slot in (1, 2, 3):
        await wait_until(arrival_ns(0, slot, 50), clock=lambda: now, sleep=sleep)
    assert sleeps == [0.015]
    assert now == 60_000_000


def test_schedule_preserves_waiting_time_even_after_fast_response(capture):
    capture["requests"] = [
        Submission(0, 50_000_000, 51_000_000, "202", "a"),
        Submission(1, 52_000_000, 53_000_000, "202", "b"),
    ]
    capture["peak"] = 1
    capture["starts"] = ["a 55000000 11", "b 56000000 12"]
    for idx, row in enumerate(capture["records"]):
        row["final_output"] = f"error:{idx}"
        row["updated_at"] = datetime.fromtimestamp((60 + idx) / 1000, UTC)
    report, _ = reconcile(**capture, rate=50)
    assert report["passed"]
    assert report["api"]["p95_ms"] == 1
    pacing = report["pacing"]
    assert pacing["target_jobs_per_s"] == 50
    assert pacing["planned_interval_ms"] == 20
    assert pacing["observed_starts_per_s"] == 19.231
    assert pacing["observed_responses_per_s"] == 37.736
    assert pacing["start_lag"]["p95_ms"] == 50
    assert pacing["scheduled_to_response"]["p95_ms"] == 51
    assert pacing["scheduled_to_result"]["p95_ms"] == 60
    assert pacing["peak_waiting"] == 1


def test_out_of_order_arrivals_and_failed_requests_still_count():
    requests = [
        Submission(1, 20_000_000, 22_000_000, "503", None),
        Submission(0, 0, 25_000_000, "202", "a"),
    ]
    timing = pacing_summary(50, 0, requests, {"a": 30_000_000})
    assert timing["scheduled_to_response"]["p50_ms"] == 2
    assert timing["scheduled_to_result"]["p50_ms"] == 30
    assert timing["observed_starts_per_s"] == 50
    assert timing["peak_waiting"] == 0
    assert timing["start_lag"]["p99_ms"] == 0
    with pytest.raises(ValueError, match="arrival slot"):
        pacing_summary(50, 0, [requests[1], requests[1]], {})


def test_single_arrival_has_no_interval():
    timing = pacing_summary(50, 0, [Submission(0, 1, 100, "503", None)], {})
    assert timing["observed_starts_per_s"] is None
    assert timing["scheduled_to_result"]["p95_ms"] is None
