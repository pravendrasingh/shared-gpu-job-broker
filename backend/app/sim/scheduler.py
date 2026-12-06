"""The scheduler: where jobs go and when nodes are bought or killed.

After every state change the broker calls `rebalance()`, which does three
things in this order:

1. reap idle nodes (but keep a node if a queued job could use it right now)
2. place queued jobs, in policy order, onto nodes that have room
3. launch new nodes for the jobs that still have nowhere to go

Placement is *best fit*: among usable nodes with enough free GPUs, prefer
the one left with the least headroom, so bigger jobs can still find a home.
"""
from __future__ import annotations

from app.domain.models import Job, JobState, Node, NodeState
from app.sim.provider import NODE_TYPES


class Scheduler:
    """Holds the placement/launch decisions; all state lives in the Broker."""

    def __init__(self, broker: "Broker") -> None:  # noqa: F821
        self.broker = broker

    # --- queue ordering (the fairness policy lives here) -----------------------
    def ordered_queue(self) -> list[Job]:
        """Queued jobs in the exact order they would be placed.

        Both policies order by priority class first (high > normal > low).
        Within a class:
          * "fifo": arrival order (global first-come-first-served).
          * "fair": the team with the least granted GPU-time *per waiting job*
            goes first. New teams (0 granted) are never starved; a team
            already consuming the cluster sees its queued jobs sink behind
            others. Ties fall back to arrival order, so a team's own jobs
            stay FIFO.
        """
        b = self.broker
        queued = [j for j in b.jobs.values() if j.state is JobState.QUEUED]
        if b.policy.ordering == "fifo":
            queued.sort(key=lambda j: (j.priority.rank, j.submitted_at))
            return queued

        queued_count: dict[str, int] = {}
        for j in queued:
            queued_count[j.team] = queued_count.get(j.team, 0) + 1

        def fair_key(j: Job):
            granted = b.granted.get(j.team, 0.0)
            return (j.priority.rank, granted / max(1, queued_count[j.team]), j.submitted_at)

        queued.sort(key=fair_key)
        return queued

    # --- placement --------------------------------------------------------------
    def _node_fits(self, node: Node, job: Job) -> bool:
        if node.state is not NodeState.READY:
            return False
        if self.broker.policy.enforce_team_isolation and node.owner_team is not None \
                and node.owner_team != job.team:
            return False
        return self.broker.node_free_gpus(node.id) >= job.gpus

    def pick_node(self, job: Job) -> Node | None:
        best: Node | None = None
        best_free: int | None = None
        for node in self.broker.nodes.values():
            if not self._node_fits(node, job):
                continue
            free = self.broker.node_free_gpus(node.id)
            if best_free is None or free < best_free:
                best, best_free = node, free
        return best

    # --- node sizing ----------------------------------------------------------------
    def choose_type(self, job: Job) -> str:
        """Which node type to launch for `job`.

        "smallest_fit" (policy A): the smallest node with enough GPUs - cost
        aware. "largest_fit" (policy B): always the biggest node.
        """
        if self.broker.policy.node_choice == "largest_fit":
            return "gpu-l"
        for name, (gpus, _price) in NODE_TYPES.items():
            if gpus >= job.gpus:
                return name
        return "gpu-l"

    # --- the entry point -------------------------------------------------------------
    def rebalance(self) -> None:
        b = self.broker
        self._reap_idle_nodes()

        pending: list[Job] = []
        for job in self.ordered_queue():
            node = self.pick_node(job)
            if node is not None:
                b.start_job(job, node)
            else:
                pending.append(job)

        for job in pending:
            b.try_launch_for(job)

    def _reap_idle_nodes(self) -> None:
        b = self.broker
        now = b.clock.now
        timeout = b.policy.idle_timeout_min * 60.0
        for node in list(b.nodes.values()):
            if node.state is not NodeState.READY or node.idle_since is None:
                continue
            if now - node.idle_since < timeout:
                continue
            # keep the node if a queued job could use it immediately: it is
            # already warm, and re-launching would cost 4-8 min plus money.
            if any(self._node_fits(node, j) for j in b.queued_jobs()):
                continue
            b.terminate_node(node, reason="idle")
