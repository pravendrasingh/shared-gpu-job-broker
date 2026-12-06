"""The Broker: the heart of the service.

It owns the clock, the jobs, the nodes, the cost ledger and the event
loop. Design rules that keep this file explainable:

1. Single-threaded event loop. Every mutation happens either in an API
   call or inside `advance_to()`; both run on the same asyncio loop, so
   there are no locks to reason about.

2. Event-driven time. `advance_to(t)` pops scheduled events in order and
   runs them; between events the clock just flows (nodes keep billing -
   segments are closed lazily, so no work is needed for "time passing").

3. Every mutation is journaled. Each state transition is (a) applied to
   in-memory state via a small `_apply_*` method and (b) appended to the
   journal. Restart = replay the journal through the same `_apply_*`
   methods. One code path, two directions.
"""
from __future__ import annotations

import heapq
import random

from app.domain.models import Job, JobState, Node, NodeState, Priority
from app.sim.clock import SimClock
from app.sim.cost import CostLedger, CostReport
from app.sim.policies import Policy
from app.sim.provider import (
    CapacityUnavailable,
    FakeCloudProvider,
    INTERRUPTIBLE_PRICE_FACTOR,
    NODE_TYPES,
)
from app.sim.scheduler import Scheduler
from app.store import JournalStore


# ---------------------------------------------------------------------------
# journal entry (de)serialization - the wire format of persistence
# ---------------------------------------------------------------------------

def job_entry(job: Job) -> dict:
    return {
        "id": job.id, "client_key": job.client_key, "team": job.team,
        "gpus": job.gpus, "est_minutes": job.est_minutes,
        "duration_minutes": job.duration_minutes, "priority": job.priority.value,
        "outcome": job.outcome.value, "submitted_at": job.submitted_at,
        "queued_end_at": job.queued_end_at,
    }


def job_from_entry(p: dict) -> Job:
    return Job(
        id=p["id"], client_key=p["client_key"], team=p["team"], gpus=p["gpus"],
        est_minutes=p["est_minutes"], duration_minutes=p["duration_minutes"],
        priority=Priority(p["priority"]), outcome=JobState(p["outcome"]),
        submitted_at=p["submitted_at"], queued_end_at=p.get("queued_end_at"),
    )


def node_entry(node: Node) -> dict:
    return {
        "id": node.id, "type": node.type, "gpus": node.gpus,
        "price_per_hour": node.price_per_hour, "interruptible": node.interruptible,
        "launched_at": node.launched_at, "ready_at": node.ready_at,
        "fail_at": node.fail_at, "owner_team": node.owner_team,
    }


def node_from_entry(p: dict) -> Node:
    return Node(
        id=p["id"], type=p["type"], gpus=p["gpus"], price_per_hour=p["price_per_hour"],
        interruptible=p["interruptible"], launched_at=p["launched_at"],
        ready_at=p.get("ready_at"), fail_at=p.get("fail_at"), owner_team=p.get("owner_team"),
    )


class Broker:
    def __init__(self, store: JournalStore, policy: Policy, seed: int = 42) -> None:
        self.store = store
        self.policy = policy
        self.rng = random.Random(seed)
        self.clock = SimClock()
        self.provider = FakeCloudProvider(self.rng)
        self.ledger = CostLedger()
        self.scheduler = Scheduler(self)

        self.jobs: dict[str, Job] = {}
        self.nodes: dict[str, Node] = {}
        self.granted: dict[str, float] = {}          # team -> GPU-seconds served so far
        self.node_used: dict[str, int] = {}          # node_id -> GPUs in use
        self.launch_cooldown: dict[str, float] = {}  # node_type -> retry not before
        self._id_by_key: dict[str, str] = {}         # client_key -> job id

        self.epoch: float = 0.0                       # virtual-seconds -> wall time
        self.speed: float = 1.0                       # live mode: virtual s per real s
        self.t0: float = 0.0                          # clock start (cost window origin)
        self.peak_alive: int = 0

        self._events: list[tuple[float, int, str, str]] = []  # (t, seq, kind, ref)
        self._seq = 0
        self._job_seq = 0
        self._node_seq = 0
        self._pending_entries: list[dict] = []
        self._meta_dirty = False

    # ======================================================================
    # journaling
    # ======================================================================
    def _j(self, kind: str, payload: dict, t: float | None = None) -> None:
        self._pending_entries.append(
            {"t": t if t is not None else self.clock.now, "kind": kind, "payload": payload}
        )

    def _flush(self) -> None:
        """Persist staged entries (plus clock/meta) in one transaction.

        A clock entry is always written, so the journal's high-water mark
        never lags behind the simulated time, even after quiet stretches
        where no event fired.
        """
        if self._meta_dirty:
            state = self.rng.getstate()
            self._j("meta.rng", {"state": [state[0], list(state[1]), state[2]]})
            self._j("meta.provider", self.provider.snapshot())
            self._meta_dirty = False
        # the clock entry also carries t0 (cost window origin) and the peak
        self._j("clock", {"t": self.clock.now, "peak_alive": self.peak_alive, "t0": self.t0})
        self.store.append(self._pending_entries)
        self._pending_entries = []

    # ======================================================================
    # small state helpers
    # ======================================================================
    def _schedule(self, t: float, kind: str, ref: str) -> None:
        self._seq += 1
        heapq.heappush(self._events, (t, self._seq, kind, ref))

    def queued_jobs(self) -> list[Job]:
        return [j for j in self.jobs.values() if j.state is JobState.QUEUED]

    def alive_node_count(self) -> int:
        return sum(1 for n in self.nodes.values() if n.state.alive)

    def node_free_gpus(self, node_id: str) -> int:
        node = self.nodes[node_id]
        return node.gpus - self.node_used.get(node_id, 0)

    def _next_id(self, prefix: str) -> str:
        if prefix == "job":
            self._job_seq += 1
            return f"job-{self._job_seq:05d}"
        self._node_seq += 1
        return f"node-{self._node_seq:04d}"

    def set_epoch(self, epoch: float, speed: float = 1.0) -> None:
        # only journal when something actually changed: a restart with the
        # same settings must not grow the journal with duplicate meta rows
        if epoch == self.epoch and speed == self.speed:
            return
        self.epoch = epoch
        self.speed = speed
        self._j("meta.epoch", {"epoch": epoch, "speed": speed})

    # ======================================================================
    # public API (called by the HTTP layer / the replay runner)
    # ======================================================================
    def start_at(self, t: float) -> None:
        """Move the clock to `t` before the first event (replay warm-up)."""
        self.clock.advance_to(t)
        self.t0 = self.clock.now

    def submit(self, *, team: str, gpus: int, est_minutes: float, priority: Priority,
               client_key: str, duration_minutes: float | None = None,
               outcome: JobState = JobState.SUCCEEDED,
               queued_end_at: float | None = None) -> tuple[Job, bool]:
        """Create a job. Idempotent on client_key (requirement 1): the same
        key twice returns the original job and does not create a second one."""
        if client_key in self._id_by_key:
            return self.jobs[self._id_by_key[client_key]], False

        job = Job(
            id=self._next_id("job"),
            client_key=client_key,
            team=team,
            gpus=gpus,
            est_minutes=est_minutes,
            duration_minutes=duration_minutes if duration_minutes is not None else est_minutes,
            priority=priority,
            outcome=outcome,
            submitted_at=self.clock.now,
            queued_end_at=queued_end_at,
        )
        self.jobs[job.id] = job
        self._id_by_key[client_key] = job.id
        self._j("job.submitted", job_entry(job))
        if queued_end_at is not None:
            self._schedule(queued_end_at, "job.queued_end", job.id)
        self.scheduler.rebalance()
        self._flush()
        return job, True

    def cancel(self, job_id: str) -> Job:
        """Cancel a queued or running job (requirement 4)."""
        job = self.jobs[job_id]
        if job.state in (JobState.QUEUED, JobState.RUNNING):
            self.end_job(job, JobState.CANCELLED)
        self._flush()
        return job

    def report_done(self, job_id: str, outcome: JobState) -> Job:
        """Client reports a running job finished early (brief: completion can
        be reported by a call to the service)."""
        job = self.jobs[job_id]
        if job.state is JobState.RUNNING and outcome in (JobState.SUCCEEDED, JobState.FAILED):
            self.end_job(job, outcome)
            self._flush()
        return job

    # --- views -----------------------------------------------------------------
    def overview(self) -> dict:
        now = self.clock.now
        counts = {s.value: 0 for s in JobState}
        for j in self.jobs.values():
            counts[j.state.value] += 1
        rep = self.ledger.report(list(self.jobs.values()), list(self.nodes.values()), self.t0, now)
        return {
            "clock": now,
            "t0": self.t0,
            "speed": self.speed,
            "policy": self.policy.name,
            "counts": {
                "queued": counts["queued"],
                "running": counts["running"],
                "succeeded": counts["succeeded"],
                "failed": counts["failed"],
                "cancelled": counts["cancelled"],
            },
            "nodes": {
                "alive": self.alive_node_count(),
                "launching": sum(1 for n in self.nodes.values() if n.state is NodeState.LAUNCHING),
                "max": self.provider.max_nodes,
                "peak": self.peak_alive,
            },
            "cost": {
                "total": rep.total_cost,
                "idle": rep.idle_cost,
                "gpu_hours": sum(t.gpu_hours for t in rep.teams),
            },
        }

    def queue_view(self) -> list[dict]:
        now = self.clock.now
        out = []
        for pos, job in enumerate(self.scheduler.ordered_queue(), start=1):
            wait = (now - job.submitted_at) / 60.0  # still queued: wait is growing
            out.append({
                "id": job.id, "team": job.team, "gpus": job.gpus,
                "est_minutes": job.est_minutes, "priority": job.priority.value,
                "state": job.state.value, "submitted_at": job.submitted_at,
                "started_at": None, "ended_at": None, "node_id": None,
                "wait_minutes": round(wait, 2), "position": pos,
            })
        return out

    def nodes_view(self) -> list[dict]:
        now = self.clock.now
        out = []
        for node in self.nodes.values():
            if not node.state.alive:
                continue
            out.append({
                "id": node.id, "type": node.type, "gpus": node.gpus,
                "used_gpus": self.node_used.get(node.id, 0),
                "state": node.state.value,
                "team": node.owner_team,
                "idle_minutes": (now - node.idle_since) / 60.0 if node.idle_since is not None else None,
                "uptime_minutes": (now - node.launched_at) / 60.0,
                "cost_so_far": self.ledger.node_cost(node.id, now),
                "interruptible": node.interruptible,
            })
        out.sort(key=lambda n: (n["state"] != "ready", n["id"]))
        return out

    def cost_report(self, t_from: float, t_to: float) -> CostReport:
        return self.ledger.report(list(self.jobs.values()), list(self.nodes.values()), t_from, t_to)

    # ======================================================================
    # simulation loop
    # ======================================================================
    def advance_to(self, t: float) -> None:
        """Run the simulation until virtual time `t`."""
        t = float(t)
        while True:
            if t <= self.clock.now:
                return
            if not self._events or self._events[0][0] > t:
                # nothing happens in between: time simply flows
                self.clock.advance_to(t)
                self._flush()  # record the clock position
                return
            et, _seq, kind, ref = heapq.heappop(self._events)
            # an event that was already due when the clock jumped (e.g. right
            # after a restart) fires now; handlers validate state, so stale
            # events are harmless no-ops
            self.clock.advance_to(max(et, self.clock.now))
            self._fire(kind, ref)
            self.scheduler.rebalance()
            self._flush()

    def tick(self, dt: float) -> None:
        """Live mode: advance the virtual clock by `dt` seconds."""
        self.advance_to(self.clock.now + dt)

    def settle(self) -> None:
        """Run until no events remain (end of replay), then stop billing."""
        # interrupt checks reschedule themselves forever; drop them here
        self._events = [e for e in self._events if e[2] != "node.interrupt_check"]
        while self._events:
            self.advance_to(self._events[0][0])
        self.stop_all_nodes()
        self._flush()

    def stop_all_nodes(self) -> None:
        for node in list(self.nodes.values()):
            if node.state.alive:
                self.terminate_node(node, reason="end_of_window")

    # ======================================================================
    # event handlers (fired by advance_to)
    # ======================================================================
    def _fire(self, kind: str, ref: str) -> None:
        if kind == "job.end":
            job = self.jobs.get(ref)
            if job is not None and job.state is JobState.RUNNING:
                self.end_job(job, job.outcome)
        elif kind == "job.queued_end":
            # replay: the trace row ends while still queued (cancelled/failed)
            job = self.jobs.get(ref)
            if job is not None and job.state is JobState.QUEUED:
                self.end_job(job, job.outcome)
        elif kind == "node.ready":
            node = self.nodes.get(ref)
            if node is not None and node.state is NodeState.LAUNCHING:
                node.state = NodeState.READY
                self._j("node.ready", {"id": ref, "t": self.clock.now})
                self._apply_node_ready(node, self.clock.now)
        elif kind == "node.failed":
            node = self.nodes.get(ref)
            if node is not None and node.state is NodeState.LAUNCHING:
                node.state = NodeState.FAILED
                node.terminated_at = self.clock.now
                self._j("node.failed", {"id": ref, "t": self.clock.now})
                self.ledger.close_segment(node.id, self.clock.now)
        elif kind == "node.reap":
            node = self.nodes.get(ref)
            if node is not None and node.state is NodeState.READY and node.idle_since is not None:
                if self.clock.now - node.idle_since >= self.policy.idle_timeout_min * 60.0 - 1e-9:
                    if not any(self.scheduler._node_fits(node, j) for j in self.queued_jobs()):
                        self.terminate_node(node, reason="idle")
        elif kind == "launch.retry":
            pass  # the rebalance right after this event retries the launch
        elif kind == "node.interrupt_check":
            self._interrupt_check(ref)
        elif kind == "node.interrupted":
            node = self.nodes.get(ref)
            if node is not None and node.state is NodeState.INTERRUPTING:
                self.terminate_node(node, reason="interrupted")

    def _interrupt_check(self, node_id: str) -> None:
        """Per-minute coin flip on interruptible nodes: ~5% of node-hours."""
        node = self.nodes.get(node_id)
        if node is None or not node.interruptible or node.state not in (NodeState.LAUNCHING, NodeState.READY):
            return
        if self.rng.random() < 0.05 / 60.0:
            self._meta_dirty = True
            node.state = NodeState.INTERRUPTING
            grace_until = self.clock.now + 120.0
            node.grace_until = grace_until
            self._j("node.interrupting", {"id": node_id, "t": self.clock.now, "grace_until": grace_until})
            self._schedule(grace_until, "node.interrupted", node_id)
            # running jobs lose their node: re-queue them (work is lost, reruns)
            for job in [j for j in self.jobs.values()
                        if j.node_id == node_id and j.state is JobState.RUNNING]:
                self._requeue_job(job)
            self._resegment(node)
            return
        self._schedule(self.clock.now + 60.0, "node.interrupt_check", node_id)

    # ======================================================================
    # state transitions: _apply_* mutate state (used live AND on restore)
    # ======================================================================
    def start_job(self, job: Job, node: Node) -> None:
        self._j("job.started", {"id": job.id, "node": node.id, "t": self.clock.now})
        self._apply_job_start(job, node, self.clock.now)
        self._schedule(self.clock.now + job.duration_minutes * 60.0, "job.end", job.id)

    def _apply_job_start(self, job: Job, node: Node, t: float) -> None:
        job.state = JobState.RUNNING
        job.started_at = t
        job.node_id = node.id
        node.owner_team = job.team
        node.last_user_team = job.team
        node.idle_since = None
        self.node_used[node.id] = self.node_used.get(node.id, 0) + job.gpus
        self._resegment(node, t, team=job.team, share=self.node_used[node.id] / node.gpus)

    def end_job(self, job: Job, state: JobState) -> None:
        if state not in (JobState.SUCCEEDED, JobState.FAILED, JobState.CANCELLED):
            raise ValueError(f"cannot end job with non-terminal state {state}")
        self._j("job.ended", {"id": job.id, "state": state.value, "t": self.clock.now})
        job.state = state
        self._apply_job_end(job, self.clock.now)

    def _apply_job_end(self, job: Job, t: float) -> None:
        job.ended_at = t
        if job.node_id is None:
            return  # ended while queued: no GPUs were used
        node = self.nodes[job.node_id]
        run_seconds = max(0.0, t - (job.started_at or t))
        # fairness accounting: credit the team with the GPUs it consumed
        self.granted[job.team] = self.granted.get(job.team, 0.0) + job.gpus * run_seconds
        self.node_used[node.id] = max(0, self.node_used.get(node.id, 0) - job.gpus)
        if self.node_used[node.id] == 0:
            node.owner_team = None
            node.idle_since = t
            self._schedule_reaper(node)
            self._resegment(node, t)  # idle segment, attributed to last user
        else:
            self._resegment(node, t, team=node.owner_team, share=self.node_used[node.id] / node.gpus)

    def _requeue_job(self, job: Job) -> None:
        node_id = job.node_id
        self.granted[job.team] = self.granted.get(job.team, 0.0) + job.gpus * max(
            0.0, self.clock.now - (job.started_at or self.clock.now)
        )
        self._j("job.requeued", {
            "id": job.id, "node": node_id, "t": self.clock.now,
            "granted": self.granted[job.team],
        })
        job.state = JobState.QUEUED
        job.started_at = None
        job.node_id = None
        self._apply_requeue(job, node_id, self.clock.now)

    def _apply_requeue(self, job: Job, node_id: str | None, t: float) -> None:
        if node_id is None or node_id not in self.node_used:
            return
        self.node_used[node_id] = max(0, self.node_used[node_id] - job.gpus)
        node = self.nodes.get(node_id)
        if node is not None and self.node_used[node_id] == 0:
            node.owner_team = None
            node.idle_since = t

    def launch_node(self, node_id: str, node_type: str, plan, owner_team: str | None) -> Node:
        gpus, price = NODE_TYPES[node_type]
        interruptible = self.policy.use_interruptible
        if interruptible:
            price *= INTERRUPTIBLE_PRICE_FACTOR
        node = Node(
            id=node_id, type=node_type, gpus=gpus, price_per_hour=price,
            interruptible=interruptible, launched_at=self.clock.now,
            ready_at=plan.ready_at, fail_at=plan.fail_at, owner_team=owner_team,
        )
        self.nodes[node_id] = node
        self.ledger.open_segment(node, self.clock.now, None, 0.0,
                                 failed_node=plan.fail_at is not None)
        self.peak_alive = max(self.peak_alive, self.alive_node_count())
        if plan.ready_at is not None:
            self._schedule(plan.ready_at, "node.ready", node_id)
        else:
            self._schedule(plan.fail_at, "node.failed", node_id)
        if interruptible:
            self._schedule(self.clock.now + 60.0, "node.interrupt_check", node_id)
        self._j("node.launched", node_entry(node))
        return node

    def try_launch_for(self, job: Job) -> None:
        """Maybe launch a node for a job that has no home right now."""
        # a node already on the way for the same team that can fit it? skip -
        # one launch serves the whole same-team burst.
        for n in self.nodes.values():
            if n.state is NodeState.LAUNCHING and n.owner_team == job.team and n.gpus >= job.gpus:
                return
        if self.alive_node_count() >= self.provider.max_nodes:
            return  # at the cap; a finishing job or the reaper frees capacity
        node_type = self.scheduler.choose_type(job)
        if self.clock.now < self.launch_cooldown.get(node_type, 0.0):
            self._schedule(self.launch_cooldown[node_type], "launch.retry", node_type)
            return
        try:
            plan = self.provider.plan_launch(self.clock.now, self._next_id("node"), node_type,
                                             self.alive_node_count())
        except CapacityUnavailable:
            # keep working (requirement 2): retry in one minute
            self._meta_dirty = True
            self.launch_cooldown[node_type] = self.clock.now + 60.0
            self._schedule(self.launch_cooldown[node_type], "launch.retry", node_type)
            return
        self._meta_dirty = True  # the provider consumed RNG (bursty failure state)
        self.launch_node(plan.node_id, node_type, plan, owner_team=job.team)

    def terminate_node(self, node: Node, reason: str) -> None:
        node.state = NodeState.TERMINATED
        node.terminated_at = self.clock.now
        self._j("node.terminated", {"id": node.id, "t": self.clock.now, "reason": reason})
        self.ledger.close_segment(node.id, self.clock.now)

    def _apply_node_ready(self, node: Node, t: float) -> None:
        if self.node_used.get(node.id, 0) == 0:
            # became ready with nothing on it: start the idle clock
            node.idle_since = t
            self._schedule_reaper(node)

    def _schedule_reaper(self, node: Node) -> None:
        assert node.idle_since is not None
        self._schedule(node.idle_since + self.policy.idle_timeout_min * 60.0, "node.reap", node.id)

    def _resegment(self, node: Node, t: float, team: str | None = None, share: float = 0.0) -> None:
        """Close the node's current cost segment and open the new reality."""
        self.ledger.resegment(node, t, team, share,
                              idle_attr_to=None if team is not None else node.last_user_team)

    # ======================================================================
    # restart: rebuild state from the journal
    # ======================================================================
    def restore_from_journal(self) -> bool:
        """Replay the journal into in-memory state. Returns True if anything
        was restored. Called once at startup - a fresh store is a no-op."""
        entries = self.store.load_all()
        if not entries:
            return False
        for e in entries:
            self._apply_entry(e)
        self._reschedule_pending()
        return True

    def _apply_entry(self, e: dict) -> None:
        kind, p, t = e["kind"], e["payload"], e["t"]
        if kind == "job.submitted":
            job = job_from_entry(p)
            self.jobs[job.id] = job
            self._id_by_key[job.client_key] = job.id
        elif kind == "job.started":
            self._apply_job_start(self.jobs[p["id"]], self.nodes[p["node"]], t)
        elif kind == "job.ended":
            job = self.jobs[p["id"]]
            job.state = JobState(p["state"])
            self._apply_job_end(job, t)
        elif kind == "job.requeued":
            job = self.jobs[p["id"]]
            self.granted[job.team] = p["granted"]
            job.state = JobState.QUEUED
            job.started_at = None
            job.node_id = None
            self._apply_requeue(job, p["node"], t)
        elif kind == "node.launched":
            node = node_from_entry(p)
            self.nodes[node.id] = node
            self.ledger.open_segment(node, t, None, 0.0, failed_node=node.fail_at is not None)
        elif kind == "node.ready":
            node = self.nodes[p["id"]]
            node.state = NodeState.READY
            self._apply_node_ready(node, t)
        elif kind == "node.failed":
            node = self.nodes[p["id"]]
            node.state = NodeState.FAILED
            node.terminated_at = t
            self.ledger.close_segment(node.id, t)
        elif kind == "node.terminated":
            node = self.nodes[p["id"]]
            node.state = NodeState.TERMINATED
            node.terminated_at = t
            self.ledger.close_segment(node.id, t)
        elif kind == "node.interrupting":
            node = self.nodes[p["id"]]
            node.state = NodeState.INTERRUPTING
            node.grace_until = p["grace_until"]
        elif kind == "meta.rng":
            s = p["state"]
            self.rng.setstate((s[0], tuple(s[1]), s[2]))
        elif kind == "meta.provider":
            self.provider.restore(p)
        elif kind == "meta.epoch":
            self.epoch = p["epoch"]
            self.speed = p["speed"]
        elif kind == "clock":
            self.peak_alive = max(self.peak_alive, p.get("peak_alive", 0))
            self.t0 = p.get("t0", self.t0)
        # every entry carries the simulated time it happened at
        self.clock.advance_to(t)

    def _reschedule_pending(self) -> None:
        """Rebuild the event queue from current state after a restore."""
        now = self.clock.now
        timeout = self.policy.idle_timeout_min * 60.0
        for job in self.jobs.values():
            if job.state is JobState.RUNNING and job.started_at is not None:
                self._schedule(job.started_at + job.duration_minutes * 60.0, "job.end", job.id)
            elif job.state is JobState.QUEUED and job.queued_end_at is not None \
                    and job.queued_end_at > now:
                self._schedule(job.queued_end_at, "job.queued_end", job.id)
        for node in self.nodes.values():
            if node.state is NodeState.LAUNCHING:
                if node.ready_at is not None and node.ready_at > now:
                    self._schedule(node.ready_at, "node.ready", node.id)
                if node.fail_at is not None and node.fail_at > now:
                    self._schedule(node.fail_at, "node.failed", node.id)
            elif node.state is NodeState.READY and node.idle_since is not None:
                self._schedule(max(now, node.idle_since + timeout), "node.reap", node.id)
            elif node.state is NodeState.INTERRUPTING and node.grace_until is not None:
                self._schedule(max(now, node.grace_until), "node.interrupted", node.id)
            if node.interruptible and node.state.alive:
                self._schedule(now + 60.0, "node.interrupt_check", node.id)
        for jid in self.jobs:
            self._job_seq = max(self._job_seq, int(jid.rsplit("-", 1)[1]))
        for nid in self.nodes:
            self._node_seq = max(self._node_seq, int(nid.rsplit("-", 1)[1]))
