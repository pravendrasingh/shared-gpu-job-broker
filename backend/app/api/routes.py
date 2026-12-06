"""HTTP API routes: the small REST interface the brief asks for.

    POST /api/jobs              submit a job (idempotent on client_key)
    GET  /api/jobs/{id}         job details
    POST /api/jobs/{id}/cancel  cancel a queued or running job
    POST /api/jobs/{id}/complete   client reports a running job finished
    GET  /api/queue             queued jobs in scheduler order
    GET  /api/nodes             live nodes with GPU occupancy and cost
    GET  /api/cost              cost report (window or absolute from/to)
    GET  /api/overview          dashboard snapshot (counts, clock, totals)
    GET  /healthz               liveness

All timestamps are rendered as ISO-8601 UTC, converted from the simulated
clock through the broker's epoch.

Concurrency note: handlers are `async def` on purpose. FastAPI runs sync
`def` handlers in a thread pool, which would touch the broker from several
threads at once. As `async def` they run on the same single event loop as
the background clock task, so all broker access is serialized by the loop
itself - no locks anywhere in the system.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Query, Request, Response

from app.api.schemas import (
    CompleteIn,
    CostReportOut,
    JobIn,
    JobOut,
    NodeOut,
    OverviewOut,
    QueueJobOut,
)
from app.domain.models import Job, JobState, Priority
from app.sim.broker import Broker

router = APIRouter()

WINDOW_UNITS = {"m": 60.0, "h": 3600.0, "d": 86400.0}


def _b(request: Request) -> Broker:
    return request.app.state.broker


def _iso(b: Broker, t: float | None) -> str | None:
    """virtual seconds -> ISO-8601 UTC wall time (through the broker epoch)"""
    if t is None:
        return None
    return datetime.fromtimestamp(b.epoch + t, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _from_iso(b: Broker, s: str) -> float:
    """ISO-8601 UTC wall time -> virtual seconds."""
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp() - b.epoch


def _job_out(b: Broker, job: Job, position: int | None = None) -> dict:
    now = b.clock.now
    if job.started_at is not None:
        wait = (job.started_at - job.submitted_at) / 60.0
    elif job.ended_at is not None:
        wait = (job.ended_at - job.submitted_at) / 60.0
    else:
        wait = (now - job.submitted_at) / 60.0
    out = {
        "id": job.id,
        "team": job.team,
        "gpus": job.gpus,
        "est_minutes": job.est_minutes,
        "priority": job.priority.value,
        "state": job.state.value,
        "submitted_at": _iso(b, job.submitted_at),
        "started_at": _iso(b, job.started_at),
        "ended_at": _iso(b, job.ended_at),
        "node_id": job.node_id,
        "wait_minutes": round(wait, 2),
    }
    if position is not None:
        out["position"] = position
    return out


@router.post("/jobs", response_model=JobOut)
async def submit_job(body: JobIn, request: Request, response: Response) -> dict:
    b = _b(request)
    job, created = b.submit(
        team=body.team,
        gpus=body.gpus,
        est_minutes=body.estimated_minutes,
        priority=Priority(body.priority),
        client_key=body.client_key,
        duration_minutes=body.duration_minutes,
    )
    # 201 when created, 200 when the key was already seen (idempotent replay)
    response.status_code = 201 if created else 200
    return _job_out(b, job)


@router.get("/jobs/{job_id}", response_model=JobOut)
async def get_job(job_id: str, request: Request) -> dict:
    b = _b(request)
    job = b.jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    return _job_out(b, job)


@router.post("/jobs/{job_id}/cancel", response_model=JobOut)
async def cancel_job(job_id: str, request: Request) -> dict:
    b = _b(request)
    job = b.jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    if job.state.terminal:
        raise HTTPException(status_code=409, detail=f"job already {job.state.value}")
    b.cancel(job_id)
    return _job_out(b, b.jobs[job_id])


@router.post("/jobs/{job_id}/complete", response_model=JobOut)
async def complete_job(job_id: str, body: CompleteIn, request: Request) -> dict:
    b = _b(request)
    job = b.jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    if job.state is not JobState.RUNNING:
        raise HTTPException(status_code=409, detail=f"job is {job.state.value}, not running")
    b.report_done(job_id, JobState(body.outcome))
    return _job_out(b, b.jobs[job_id])


@router.get("/queue", response_model=list[QueueJobOut])
async def list_queue(request: Request) -> list[dict]:
    b = _b(request)
    out = []
    for item in b.queue_view():
        item["submitted_at"] = _iso(b, item["submitted_at"])
        out.append(item)
    return out


@router.get("/nodes", response_model=list[NodeOut])
async def list_nodes(request: Request) -> list[dict]:
    return _b(request).nodes_view()


@router.get("/cost", response_model=CostReportOut)
async def cost_report(
    request: Request,
    window: str | None = Query(default=None, description="e.g. 30m, 24h, 7d (ends now)"),
    from_: str | None = Query(default=None, alias="from"),
    to: str | None = Query(default=None),
) -> dict:
    b = _b(request)
    if from_ is not None and to is not None:
        t_from, t_to = _from_iso(b, from_), _from_iso(b, to)
    else:
        if window in (None, "all"):
            t_from = b.t0
        else:
            m = re.fullmatch(r"(\d+)([mhd])", window or "")
            if m is None:
                raise HTTPException(status_code=422, detail="window must be like 30m, 24h, 7d or 'all'")
            t_from = b.clock.now - int(m.group(1)) * WINDOW_UNITS[m.group(2)]
        t_to = b.clock.now
    if t_to < t_from:
        raise HTTPException(status_code=422, detail="to < from")
    rep = b.cost_report(t_from, t_to)
    return {
        "from": _iso(b, rep.t_from),
        "to": _iso(b, rep.t_to),
        "teams": [
            {"team": t.team, "gpu_hours": round(t.gpu_hours, 3),
             "job_cost": round(t.job_cost, 4), "idle_cost": round(t.idle_cost, 4),
             "total": round(t.total, 4)}
            for t in rep.teams
        ],
        "platform": {k: round(v, 4) for k, v in rep.platform.items()},
        "total_cost": round(rep.total_cost, 4),
    }


@router.get("/overview", response_model=OverviewOut)
async def overview(request: Request) -> dict:
    b = _b(request)
    ov = b.overview()
    ov["clock"] = _iso(b, ov["clock"])
    return ov
