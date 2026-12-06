"""Pure domain types: what a job and a node are.

No FastAPI, no SQLite, no timekeeping here - just data and state machines,
so the core concepts can be read (and unit-tested) in isolation.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class Priority(str, Enum):
    """Job priority as supplied by the client."""

    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"

    @property
    def rank(self) -> int:
        """Sort order: high (0) before normal (1) before low (2).

        High priority only orders the queue - it does NOT preempt running
        jobs (documented decision, see README "Decisions").
        """
        return {"high": 0, "normal": 1, "low": 2}[self.value]


class JobState(str, Enum):
    """Job lifecycle: queued -> running -> succeeded | failed | cancelled."""

    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def terminal(self) -> bool:
        return self in (JobState.SUCCEEDED, JobState.FAILED, JobState.CANCELLED)


class NodeState(str, Enum):
    """Node lifecycle inside the fake provider."""

    LAUNCHING = "launching"        # billed, still 4-8 min from usable
    READY = "ready"                # can run jobs (busy or idle)
    INTERRUPTING = "interrupting"  # interruptible reclamation: 2-min grace
    TERMINATED = "terminated"      # ended, billing stopped
    FAILED = "failed"              # launch never became ready (reported +15 min)

    @property
    def alive(self) -> bool:
        return self in (NodeState.LAUNCHING, NodeState.READY, NodeState.INTERRUPTING)


@dataclass
class Job:
    """One unit of work submitted by a team."""

    id: str
    client_key: str            # idempotency key supplied by the client
    team: str
    gpus: int                  # 1, 2, 4 or 8
    est_minutes: float         # the estimate the team gave at submission
    duration_minutes: float    # actual runtime (simulation or replay truth)
    priority: Priority
    # planned terminal outcome when the job runs its full duration
    # (live: always succeeded; replay: taken from the trace row)
    outcome: JobState = JobState.SUCCEEDED
    state: JobState = JobState.QUEUED
    submitted_at: float = 0.0
    started_at: float | None = None
    ended_at: float | None = None
    node_id: str | None = None
    # replay-only: if the job is still queued at this virtual time, the trace
    # says it ends (cancelled/failed) while queued. None => no such deadline.
    queued_end_at: float | None = None

    @property
    def wait_seconds(self) -> float:
        """Time spent in the queue (the metric fairness is measured by)."""
        end = self.started_at if self.started_at is not None else (
            self.ended_at if self.ended_at is not None else None
        )
        if end is None:
            return 0.0  # still queued; callers use now - submitted_at
        return max(0.0, end - self.submitted_at)


@dataclass
class Node:
    """A rented cloud machine: 1, 4 or 8 GPUs, billed per second."""

    id: str
    type: str                          # gpu-s | gpu-m | gpu-l
    gpus: int
    price_per_hour: float              # already includes any discount
    interruptible: bool
    state: NodeState = NodeState.LAUNCHING
    launched_at: float = 0.0
    ready_at: float | None = None      # planned readiness (set at launch)
    fail_at: float | None = None       # set at launch if it will fail at +15 min
    terminated_at: float | None = None
    # Security constraint: one team's data on a machine at a time.
    owner_team: str | None = None      # team whose jobs run on it now (None = free)
    last_user_team: str | None = None  # who used it last -> idle cost attribution
    idle_since: float | None = None    # when the last job finished (None = busy)
    grace_until: float | None = None   # interruptible: reclamation deadline
