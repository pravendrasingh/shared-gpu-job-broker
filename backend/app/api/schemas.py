"""HTTP API: request/response schemas (pydantic models)."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class JobIn(BaseModel):
    """Submit a job. `client_key` is the client's idempotency key: sending the
    same key again returns the original job instead of creating a new one."""

    team: str = Field(min_length=1, max_length=64, examples=["vision"])
    gpus: Literal[1, 2, 4, 8]
    estimated_minutes: float = Field(gt=0, le=24 * 60 * 7, examples=[60])
    priority: Literal["low", "normal", "high"] = "normal"
    client_key: str = Field(min_length=1, max_length=128)
    # optional override of the simulated runtime (defaults to the estimate)
    duration_minutes: float | None = Field(default=None, gt=0)


class JobOut(BaseModel):
    id: str
    team: str
    gpus: int
    est_minutes: float
    priority: str
    state: str
    submitted_at: str
    started_at: str | None
    ended_at: str | None
    node_id: str | None
    wait_minutes: float | None


class QueueJobOut(JobOut):
    position: int


class NodeOut(BaseModel):
    id: str
    type: str
    gpus: int
    used_gpus: int
    state: str
    team: str | None
    idle_minutes: float | None
    uptime_minutes: float
    cost_so_far: float
    interruptible: bool


class CompleteIn(BaseModel):
    """Client-reported completion of a running job (finishes early)."""

    outcome: Literal["succeeded", "failed"]


class TeamCostOut(BaseModel):
    team: str
    gpu_hours: float
    job_cost: float
    idle_cost: float
    total: float


class CostReportOut(BaseModel):
    from_: str = Field(alias="from")
    to: str
    teams: list[TeamCostOut]
    platform: dict[str, float]
    total_cost: float

    model_config = {"populate_by_name": True}


class OverviewOut(BaseModel):
    clock: str
    speed: float
    policy: str
    counts: dict[str, int]
    nodes: dict[str, int]
    cost: dict[str, float]
