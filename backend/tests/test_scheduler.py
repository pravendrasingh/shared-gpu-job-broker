"""Tests for placement, team isolation, priority ordering and the reaper."""
from __future__ import annotations

from tests.conftest import submit, wait_ready

from app.domain.models import JobState, NodeState


def test_job_starts_on_ready_node(broker):
    j = submit(broker, gpus=4, est=60)
    assert j.state is JobState.QUEUED  # node still launching
    wait_ready(broker)
    assert j.state is JobState.RUNNING
    assert j.started_at is not None


def test_same_team_shares_node_without_new_launch(broker):
    # 2 GPUs on a 4-GPU node leaves room for a 1-GPU sibling job
    j1 = submit(broker, team="vision", gpus=2, est=600, key="a")
    j2 = submit(broker, team="vision", gpus=1, est=600, key="b")  # same node on the way
    wait_ready(broker)
    assert j1.state is JobState.RUNNING and j2.state is JobState.RUNNING
    assert j2.node_id == j1.node_id
    assert len(broker.nodes) == 1  # no redundant launch (look-ahead + skip logic)
    assert broker.node_free_gpus(j1.node_id) == 1


def test_team_isolation_one_team_per_node(broker):
    j1 = submit(broker, team="vision", gpus=4, est=600, key="a")
    wait_ready(broker)
    assert j1.state is JobState.RUNNING
    j2 = submit(broker, team="speech", gpus=1, est=600, key="b")
    wait_ready(broker)  # speech got its own node: it needs a full start-up
    # speech's job cannot sit on vision's machine while vision's runs
    assert j2.node_id != j1.node_id
    assert j2.state is JobState.RUNNING
    assert broker.nodes[j2.node_id].owner_team == "speech"
    assert broker.nodes[j1.node_id].owner_team == "vision"


def test_priority_orders_queue_and_wins_contention(broker):
    # four 2-GPU jobs for one 4-GPU node: only two fit at a time
    submit(broker, team="vision", gpus=2, est=600, key="a")
    submit(broker, team="vision", gpus=2, est=600, key="b")
    low = submit(broker, team="vision", gpus=2, est=600, prio="low", key="c")
    high = submit(broker, team="vision", gpus=2, est=600, prio="high", key="d")
    # queue order must be priority-first
    assert [j.id for j in broker.scheduler.ordered_queue()][0] == high.id
    wait_ready(broker)
    # high is served first on the first node; low is still waiting
    # (job "b" is starting up on a second node, but that comes after low
    # in the queue - priority is preserved)
    assert high.state is JobState.RUNNING
    assert low.state is JobState.QUEUED
    assert high.node_id is not None


def test_fifo_within_same_team_and_priority(broker):
    j1 = submit(broker, team="vision", gpus=1, est=600, key="a")
    j2 = submit(broker, team="vision", gpus=1, est=600, key="b")
    order = [j.id for j in broker.scheduler.ordered_queue()]
    assert order == [j1.id, j2.id]


def test_smallest_fit_node_choice(broker):
    j = submit(broker, team="vision", gpus=1, est=60, key="a")
    wait_ready(broker)
    assert j.node_id is not None
    assert broker.nodes[j.node_id].type == "gpu-s"  # 1 GPU asked -> 1 GPU node


def test_same_team_burst_does_not_stack_redundant_launches(broker):
    # five same-team jobs arriving while the first node is still launching:
    # only ONE node may be on the way (the skip rule), even though each job
    # could not fit a launching node
    for i in range(5):
        submit(broker, team="vision", gpus=1, est=600, key=f"k{i}")
    assert len(broker.nodes) == 1
    assert all(j.state is JobState.QUEUED for j in broker.jobs.values())
    # each 1-GPU job ends up on its own node under smallest-fit; five start-ups
    # in a row take at worst 5 x 8 min, so allow 45
    broker.advance_to(broker.clock.now + 45 * 60)
    assert len(broker.nodes) == 5
    assert all(j.state is JobState.RUNNING for j in broker.jobs.values())


def test_capacity_crush_delays_but_does_not_block(broker):
    # the provider is in a capacity crunch for 2 minutes: launches are
    # refused, the broker retries on a cooldown, and the job still runs
    broker.provider._crunch_until = broker.clock.now + 120.0
    j = submit(broker, team="vision", gpus=1, est=10, key="a")
    assert j.state is JobState.QUEUED
    assert not broker.nodes  # nothing launched during the crunch
    broker.advance_to(broker.clock.now + 25 * 60)
    assert j.state is JobState.SUCCEEDED


def test_idle_reaper_terminates_after_timeout(broker):
    j = submit(broker, team="vision", gpus=1, est=5, key="a")
    broker.advance_to(broker.clock.now + 10 * 60)
    assert j.state is JobState.RUNNING
    node = broker.nodes[j.node_id]
    end = j.started_at + 5 * 60
    broker.advance_to(end + 1)
    assert node.state is NodeState.READY
    assert node.idle_since == end
    # just under the 5-minute timeout: still alive
    broker.advance_to(node.idle_since + 5 * 60 - 1)
    assert node.state is NodeState.READY
    # just over: reaped
    broker.advance_to(node.idle_since + 5 * 60 + 1)
    assert node.state is NodeState.TERMINATED
    assert node.terminated_at == node.idle_since + 5 * 60


def test_node_not_reaped_when_queued_job_fits(broker):
    j1 = submit(broker, team="vision", gpus=1, est=5, key="a")
    broker.advance_to(broker.clock.now + 10 * 60)
    node = broker.nodes[j1.node_id]
    end = j1.started_at + 5 * 60
    broker.advance_to(end + 1)
    idle = node.idle_since
    assert idle is not None
    # a job that fits the idle node: it starts on the warm node, so the
    # node survives well past the 5-minute idle timeout
    j2 = submit(broker, team="vision", gpus=1, est=600, key="b")
    assert j2.state is JobState.RUNNING
    assert j2.node_id == node.id
    broker.advance_to(idle + 10 * 60)
    assert node.state is NodeState.READY  # not reaped
