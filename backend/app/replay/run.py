"""Replay runner + analysis (brief requirement 8).

    python -m app.replay.run --policy both

Feeds every trace row through a real Broker on an in-memory journal, lets
the simulation settle, then reports:

* data report (what was wrong in the CSV and how it was handled)
* wait-time percentiles per team (and overall)
* total cost, per-team cost, idle share, failed launches, peak nodes
* a comparison of policy A vs policy B when --policy both

Replay semantics (from the brief's clarifications):
* actual_minutes is the job's *duration*; the terminal state applies
  duration_minutes after the job starts.
* failed/cancelled rows also end at submission + actual_minutes if the job
  was still queued then (they still count for wait time).
"""
from __future__ import annotations

import argparse
import json
import math
import os
from collections import Counter, defaultdict
from dataclasses import asdict
from pathlib import Path

from app.config import REPO_ROOT
from app.domain.models import JobState
from app.sim.broker import Broker
from app.sim.policies import POLICIES, Policy
from app.store import JournalStore
from app.replay.trace import load_trace


def _percentiles(vals: list[float], ps=(50, 90, 95, 99)) -> dict[str, float | None]:
    if not vals:
        return {f"p{p}": None for p in ps}
    s = sorted(vals)
    out = {}
    for p in ps:
        idx = min(len(s) - 1, max(0, math.ceil(p / 100.0 * len(s)) - 1))
        out[f"p{p}"] = round(s[idx], 2)
    return out


def _cost_dict(rep) -> dict:
    return {
        "teams": [
            {"team": t.team, "gpu_hours": round(t.gpu_hours, 2),
             "job_cost": round(t.job_cost, 2), "idle_cost": round(t.idle_cost, 2),
             "total": round(t.total, 2)}
            for t in rep.teams
        ],
        "platform": {k: round(v, 2) for k, v in rep.platform.items()},
        "total_cost": round(rep.total_cost, 2),
        "idle_cost": round(rep.idle_cost, 2),
    }


def run_replay(policy: Policy, trace_path: str, seed: int = 42) -> dict:
    """Run one full trace replay under `policy` and return the report dict."""
    rows, data_rep, epoch = load_trace(trace_path)
    store = JournalStore(":memory:")
    broker = Broker(store, policy, seed=seed)
    broker.set_epoch(epoch, speed=1.0)
    broker.start_at(rows[0].submitted_at - 60.0)  # start 1 min before the first row

    for row in rows:
        broker.advance_to(row.submitted_at)
        queued_end = (
            row.submitted_at + row.actual_minutes * 60.0
            if row.outcome is not JobState.SUCCEEDED else None
        )
        broker.submit(
            team=row.team,
            gpus=row.gpus,
            est_minutes=row.est_minutes,
            priority=row.priority,
            client_key=row.client_key,
            duration_minutes=row.actual_minutes,
            outcome=row.outcome,
            queued_end_at=queued_end,
        )

    broker.settle()  # run out the queue, then stop billing
    t0, t1 = broker.t0, broker.clock.now

    jobs = list(broker.jobs.values())
    waits: dict[str, list[float]] = defaultdict(list)
    for j in jobs:
        if j.ended_at is None and j.started_at is None:  # still queued (shouldn't happen)
            continue
        anchor = j.started_at if j.started_at is not None else j.ended_at
        waits[j.team].append(max(0.0, (anchor - j.submitted_at) / 60.0))

    cost = broker.ledger.report(jobs, list(broker.nodes.values()), t0, t1)
    report = {
        "policy": policy.name,
        "seed": seed,
        "window_seconds": round(t1 - t0, 1),
        "data": asdict(data_rep),
        "jobs": {
            "submitted_rows": data_rep.total_rows,
            "accepted": len(broker.jobs),
            "outcomes": dict(Counter(j.state.value for j in jobs)),
        },
        "wait_minutes": {
            "overall": _percentiles([w for ws in waits.values() for w in ws]),
            "per_team": {team: _percentiles(vals) for team, vals in sorted(waits.items())},
        },
        "cost": _cost_dict(cost),
        "nodes": {
            "launched": len(broker.nodes),
            "failed_launches": sum(1 for n in broker.nodes.values() if n.state.value == "failed"),
            "peak_alive": broker.peak_alive,
        },
    }
    store.close()
    return report


def _fmt_waits(w: dict) -> str:
    return " / ".join(f"{k} {v}m" for k, v in w.items() if v is not None)


def _print_report(rep: dict) -> None:
    print(f"\n=== Replay: {rep['policy']} ===")
    d = rep["data"]
    print(f"rows: {d['total_rows']} accepted {d['accepted']} "
          f"(rejected {len(d['rejected'])}, duplicates suppressed {d['duplicates']}, "
          f"non-utc {d['non_utc']}, out-of-order {d['out_of_order']})")
    for row_no, reason in d["rejected"]:
        print(f"  rejected line {row_no}: {reason}")
    print(f"jobs: {rep['jobs']['outcomes']}")
    print(f"wait (min) overall: {_fmt_waits(rep['wait_minutes']['overall'])}")
    for team, w in rep["wait_minutes"]["per_team"].items():
        print(f"  {team:10s} {_fmt_waits(w)}")
    c = rep["cost"]
    print(f"total cost: ${c['total_cost']:.2f}  (idle ${c['idle_cost']:.2f}, "
          f"platform ${sum(c['platform'].values()):.2f})")
    for t in c["teams"]:
        print(f"  {t['team']:10s} gpu-h {t['gpu_hours']:7.1f}  job ${t['job_cost']:8.2f}  "
              f"idle ${t['idle_cost']:7.2f}  total ${t['total']:8.2f}")
    print(f"nodes: {rep['nodes']['launched']} launched, {rep['nodes']['failed_launches']} failed, "
          f"peak alive {rep['nodes']['peak_alive']}")


def _print_comparison(a: dict, b: dict) -> None:
    print("\n=== Policy comparison (same trace, same seed) ===")
    print(f"{'metric':34s} {'A: fair, smallest-fit, 5m reaper':>28s} {'B: FIFO, gpu-l, 30m reaper':>28s}")
    ca, cb = a["cost"], b["cost"]
    oa, ob = a["wait_minutes"]["overall"], b["wait_minutes"]["overall"]
    rows = [
        ("total cost", f"${ca['total_cost']:.2f}", f"${cb['total_cost']:.2f}"),
        ("idle cost", f"${ca['idle_cost']:.2f}", f"${cb['idle_cost']:.2f}"),
        ("failed launches", str(a["nodes"]["failed_launches"]), str(b["nodes"]["failed_launches"])),
        ("nodes launched", str(a["nodes"]["launched"]), str(b["nodes"]["launched"])),
        ("wait p50 (min)", str(oa["p50"]), str(ob["p50"])),
        ("wait p90 (min)", str(oa["p90"]), str(ob["p90"])),
        ("wait p95 (min)", str(oa["p95"]), str(ob["p95"])),
        ("wait p99 (min)", str(oa["p99"]), str(ob["p99"])),
    ]
    for name, va, vb in rows:
        print(f"{name:34s} {va:>28s} {vb:>28s}")
    print("\nper-team wait p95 (min) / per-team cost ($):")
    for team in sorted(set(a["wait_minutes"]["per_team"]) | set(b["wait_minutes"]["per_team"])):
        wa = a["wait_minutes"]["per_team"].get(team, {}).get("p95")
        wb = b["wait_minutes"]["per_team"].get(team, {}).get("p95")
        ta = next((t["total"] for t in a["cost"]["teams"] if t["team"] == team), 0.0)
        tb = next((t["total"] for t in b["cost"]["teams"] if t["team"] == team), 0.0)
        print(f"  {team:10s} A p95 {str(wa):>7s}  ${ta:8.2f}   |   B p95 {str(wb):>7s}  ${tb:8.2f}")


def main() -> None:
    ap = argparse.ArgumentParser(description="Replay the synthetic trace through the broker")
    ap.add_argument("--trace", default=str(REPO_ROOT / "data" / "01a_trace.csv"))
    ap.add_argument("--policy", default="both", choices=["A", "B", "both"])
    ap.add_argument("--reports-dir", default=str(REPO_ROOT / "reports"))
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    results: dict[str, dict] = {}
    for p in (["A", "B"] if args.policy == "both" else [args.policy]):
        rep = run_replay(POLICIES[p], args.trace, seed=args.seed)
        results[p] = rep
        _print_report(rep)

    os.makedirs(args.reports_dir, exist_ok=True)
    for p, rep in results.items():
        out = Path(args.reports_dir) / f"replay_{p}.json"
        out.write_text(json.dumps(rep, indent=2), encoding="utf-8")
        print(f"\nwrote {out}")

    if args.policy == "both":
        _print_comparison(results["A"], results["B"])
        cmp_path = Path(args.reports_dir) / "compare.json"
        cmp_path.write_text(json.dumps({"A": results["A"], "B": results["B"]}, indent=2),
                            encoding="utf-8")
        print(f"wrote {cmp_path}")


if __name__ == "__main__":
    main()
