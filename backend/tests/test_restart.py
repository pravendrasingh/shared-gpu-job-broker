"""Restart safety (requirement 7): kill the process, rebuild from the
journal, assert the world is identical, and that the simulation continues."""
from __future__ import annotations

from app.domain.models import JobState, Priority
from app.sim.broker import Broker
from app.sim.policies import POLICY_A
from app.store import JournalStore
from tests.conftest import submit, wait_ready


def _snap(b: Broker) -> dict:
    return {
        "clock": b.clock.now,
        "jobs": {jid: (j.state.value, j.started_at, j.ended_at, j.node_id)
                 for jid, j in sorted(b.jobs.items())},
        "nodes": {nid: (n.state.value, n.owner_team, n.idle_since, n.terminated_at,
                        n.launched_at, n.ready_at, n.fail_at)
                  for nid, n in sorted(b.nodes.items())},
        "granted": {k: round(v, 9) for k, v in sorted(b.granted.items())},
        "segments": [(s.node_id, s.t0, s.t1, s.team, round(s.gpu_share, 9),
                      s.idle_attr_to, s.failed_node)
                     for s in sorted(b.ledger.segments, key=lambda s: (s.node_id, s.t0))],
    }


def _build(db_path: str) -> Broker:
    # seed 7: first launches succeed (the restored RNG state then takes over)
    b = Broker(JournalStore(db_path), POLICY_A, seed=7)
    b.set_epoch(1_740_000_000.0)
    if not b.restore_from_journal():
        b.start_at(0.0)
    return b


def test_restart_preserves_jobs_nodes_and_cost(tmp_path):
    db = str(tmp_path / "broker.db")

    b1 = _build(db)
    submit(b1, team="vision", gpus=4, est=30, key="a")
    submit(b1, team="speech", gpus=8, est=30, key="b")
    b1.advance_to(12 * 60)  # nodes should be ready, jobs running
    assert b1.jobs["job-00001"].state is JobState.RUNNING
    before = _snap(b1)
    cost_before = b1.ledger.report(list(b1.jobs.values()), list(b1.nodes.values()),
                                   0, b1.clock.now).total_cost
    b1.store.close()  # "process dies"

    b2 = _build(db)
    assert _snap(b2) == before, "state after restart must be identical"
    assert b2.epoch == 1_740_000_000.0

    # ...and the simulation continues: jobs finish, nodes keep billing
    b2.advance_to(45 * 60)
    assert b2.jobs["job-00001"].state is JobState.SUCCEEDED
    assert b2.jobs["job-00002"].state is JobState.SUCCEEDED
    cost_after = b2.ledger.report(list(b2.jobs.values()), list(b2.nodes.values()),
                                  0, b2.clock.now).total_cost
    assert cost_after > cost_before  # cost history is continuous
    # idempotency still works after restart
    j, created = b2.submit(team="vision", gpus=4, est_minutes=30,
                           priority=Priority.NORMAL, client_key="a")
    assert not created and j.id == "job-00001"
    b2.store.close()


def test_restart_mid_queue(tmp_path):
    db = str(tmp_path / "broker.db")
    b1 = _build(db)
    # 10 one-GPU jobs from 3 teams -> at least one node; some stay queued
    for i in range(10):
        submit(b1, team=f"t{i % 3}", gpus=1, est=60, key=f"k{i}")
    b1.advance_to(2 * 60)  # mid launch
    before = _snap(b1)
    b1.store.close()

    b2 = _build(db)
    assert _snap(b2) == before
    b2.settle()
    assert all(j.state.terminal for j in b2.jobs.values())
    assert not b2._events
    b2.store.close()
