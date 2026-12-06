"""Cost accounting: an append-only ledger of node-time segments.

Model
-----
A *segment* is a period on one node during which its cost attribution did
not change. The attribution of a segment is fixed when it opens:

* team is not None   -> the team's jobs are running on the node; the team is
                        charged `gpu_share` of the node price (you pay for the
                        GPUs you use), the rest is fragmentation waste.
* team is None       -> the node sat idle. Idle cost follows the node's last
                        user (documented decision): `idle_attr_to` names that
                        team, or None when no team ever used the node
                        (e.g. a failed launch) -> platform bucket.

The ledger is only ever appended to. Reports for any time window are
computed by clipping segments to that window, which is what makes cost
history trivially restart-safe: the journal holds the segments.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace

from app.domain.models import Job, Node
from app.sim.provider import MIN_BILLING_SECONDS

# Platform buckets: costs that no team caused.
PLATFORM_BUCKETS = ("fragmentation", "failed_launches", "min_charge", "unattributed_idle")


@dataclass
class Segment:
    node_id: str
    node_type: str
    price_per_hour: float
    t0: float
    t1: float
    team: str | None
    gpu_share: float          # of the node's GPUs, used by `team` (0 when idle)
    idle_attr_to: str | None  # idle attribution (only when team is None)
    failed_node: bool = False  # True for every segment of a launch that failed


@dataclass
class TeamCost:
    team: str
    gpu_hours: float = 0.0
    job_cost: float = 0.0
    idle_cost: float = 0.0

    @property
    def total(self) -> float:
        return self.job_cost + self.idle_cost


@dataclass
class CostReport:
    t_from: float
    t_to: float
    teams: list[TeamCost] = field(default_factory=list)
    platform: dict[str, float] = field(default_factory=lambda: dict.fromkeys(PLATFORM_BUCKETS, 0.0))

    @property
    def total_cost(self) -> float:
        return sum(t.total for t in self.teams) + sum(self.platform.values())

    @property
    def idle_cost(self) -> float:
        return sum(t.idle_cost for t in self.teams)


class CostLedger:
    """Append-only record of segments. One open segment per live node."""

    def __init__(self) -> None:
        self.segments: list[Segment] = []
        self._open: dict[str, Segment] = {}

    # --- mutation (called by the broker on every state change) ----------------
    def open_segment(self, node: Node, t: float, team: str | None, gpu_share: float,
                     idle_attr_to: str | None = None, failed_node: bool = False) -> None:
        assert node.id not in self._open, f"node {node.id} already has an open segment"
        self._open[node.id] = Segment(
            node_id=node.id, node_type=node.type, price_per_hour=node.price_per_hour,
            t0=t, t1=t, team=team, gpu_share=gpu_share,
            idle_attr_to=idle_attr_to, failed_node=failed_node,
        )

    def close_segment(self, node_id: str, t: float) -> None:
        """Close the node's open segment at time t (zero-length ones are dropped)."""
        seg = self._open.pop(node_id)
        seg.t1 = t
        if t > seg.t0:
            self.segments.append(seg)

    def resegment(self, node: Node, t: float, team: str | None, gpu_share: float,
                  idle_attr_to: str | None = None, failed_node: bool = False) -> None:
        """The node's cost reality changed at time t: close the old segment,
        open the new one. The broker calls this on every job start/end."""
        if node.id in self._open:
            self.close_segment(node.id, t)
        self.open_segment(node, t, team, gpu_share,
                          idle_attr_to=idle_attr_to, failed_node=failed_node)

    def node_cost(self, node_id: str, until: float) -> float:
        """Total billed so far for one node (closed segments + the open one)."""
        total = 0.0
        for seg in self.segments:
            if seg.node_id != node_id or until <= seg.t0:
                continue
            total += (min(seg.t1, until) - seg.t0) * seg.price_per_hour / 3600.0
        seg = self._open.get(node_id)
        if seg is not None and until > seg.t0:
            total += (until - seg.t0) * seg.price_per_hour / 3600.0
        return total

    # --- reporting ------------------------------------------------------------
    def report(self, jobs: list[Job], nodes: list[Node], t_from: float, t_to: float) -> CostReport:
        """Compute the cost report for window [t_from, t_to).

        Reconciliation invariant (tested):
            total_cost == sum(team.job_cost + team.idle_cost) + sum(platform)
        """
        rep = CostReport(t_from=t_from, t_to=t_to)
        by_team: dict[str, TeamCost] = {}

        def team_cost(team: str) -> TeamCost:
            if team not in by_team:
                by_team[team] = TeamCost(team=team)
            return by_team[team]

        # 1) node segment costs, clipped to the window. Open segments (live
        #    nodes whose current reality has not closed yet) are extended to
        #    t_to so running work shows up in live reports, not only after
        #    the node has been terminated.
        segs = list(self.segments)
        for open_seg in self._open.values():
            segs.append(replace(open_seg, t1=max(open_seg.t1, t_to)))
        for seg in segs:
            a, b = max(seg.t0, t_from), min(seg.t1, t_to)
            if b <= a:
                continue
            cost = (b - a) * seg.price_per_hour / 3600.0
            if seg.team is not None:
                tc = team_cost(seg.team)
                tc.job_cost += cost * seg.gpu_share
                rep.platform["fragmentation"] += cost * (1.0 - seg.gpu_share)
            elif seg.failed_node:
                rep.platform["failed_launches"] += cost
            elif seg.idle_attr_to is not None:
                team_cost(seg.idle_attr_to).idle_cost += cost
            else:
                rep.platform["unattributed_idle"] += cost

        # 2) 10-minute minimum charge: nodes billed for less than 600s owe the
        #    difference. It punishes short-lived nodes (a scheduler behaviour,
        #    not a team's), so it goes to a platform bucket.
        for node in nodes:
            if node.terminated_at is None:
                continue
            if node.launched_at >= t_to or node.terminated_at <= t_from:
                continue
            uptime = node.terminated_at - node.launched_at
            if uptime < MIN_BILLING_SECONDS:
                rep.platform["min_charge"] += (
                    MIN_BILLING_SECONDS - uptime
                ) * node.price_per_hour / 3600.0

        # 3) GPU-hours per team: requested GPUs x hours actually running,
        #    clipped to the window (brief definition). Jobs still running at
        #    the window's end are counted up to t_to.
        for job in jobs:
            if job.started_at is None:
                continue
            end = job.ended_at if job.ended_at is not None else t_to
            a, b = max(job.started_at, t_from), min(end, t_to)
            if b <= a:
                continue
            team_cost(job.team).gpu_hours += job.gpus * (b - a) / 3600.0

        rep.teams = sorted(by_team.values(), key=lambda t: t.total, reverse=True)
        return rep
