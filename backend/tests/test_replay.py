"""Replay tests on the real trace file (requirement 8).

These are the money tests: the full week of data flows through the broker
and the invariants that matter for the report must hold.
"""
from __future__ import annotations

from app.config import REPO_ROOT
from app.replay.run import run_replay
from app.sim.policies import POLICY_A, POLICY_B

TRACE = str(REPO_ROOT / "data" / "01a_trace.csv")


def test_trace_data_problems_detected():
    rep = run_replay(POLICY_A, TRACE, seed=42)
    d = rep["data"]
    assert d["total_rows"] == 494
    # the trace contains deliberately bad rows (exact counts, audited by hand):
    assert d["non_utc"] == 15        # +01:00 / -07:00 timestamps
    assert d["out_of_order"] == 15   # rows not sorted by time
    assert d["duplicates"] == 14     # exact duplicate submissions (6 pairs + 8 in the burst)
    assert len(d["rejected"]) == 2   # invalid GPU counts: line 88 (gpus=3), line 393 (gpus=16)
    assert d["accepted"] == d["total_rows"] - len(d["rejected"])


def test_replay_all_jobs_reach_terminal_state():
    rep = run_replay(POLICY_A, TRACE, seed=42)
    outcomes = rep["jobs"]["outcomes"]
    assert sum(outcomes.values()) == rep["jobs"]["accepted"]
    assert "queued" not in outcomes
    assert "running" not in outcomes
    assert outcomes.get("succeeded", 0) > 0
    assert outcomes.get("failed", 0) > 0
    assert outcomes.get("cancelled", 0) > 0


def test_replay_cost_reconciles_and_waits_exist():
    rep = run_replay(POLICY_A, TRACE, seed=42)
    c = rep["cost"]
    # books balance (values are rounded to cents in the report)
    total = sum(t["job_cost"] + t["idle_cost"] for t in c["teams"]) + sum(c["platform"].values())
    assert abs(total - c["total_cost"]) < 0.05 * len(c["teams"]) + 0.05
    assert c["total_cost"] > 0
    assert c["idle_cost"] > 0, "idle time must cost money in this workload"
    # wait percentiles exist overall and per team, and are non-negative
    w = rep["wait_minutes"]["overall"]
    assert all(v is not None and v >= 0 for v in w.values())
    for team, per in rep["wait_minutes"]["per_team"].items():
        assert per["p50"] is not None and per["p50"] >= 0
    # GPU-hours were consumed
    assert sum(t["gpu_hours"] for t in c["teams"]) > 0


def test_replay_policy_b_runs_and_differs():
    a = run_replay(POLICY_A, TRACE, seed=42)
    b = run_replay(POLICY_B, TRACE, seed=42)
    assert a["cost"]["total_cost"] > 0 and b["cost"]["total_cost"] > 0
    # both policies must process the same jobs
    assert a["jobs"]["accepted"] == b["jobs"]["accepted"]
    # the two policies should not produce identical results
    assert (a["cost"]["total_cost"], a["wait_minutes"]["overall"]) != \
           (b["cost"]["total_cost"], b["wait_minutes"]["overall"])


def test_replay_deterministic_under_seed():
    r1 = run_replay(POLICY_A, TRACE, seed=1234)
    r2 = run_replay(POLICY_A, TRACE, seed=1234)
    assert r1 == r2
