"""Scheduling policies.

A policy is a named bundle of the decisions that actually differ between
"ways of running this service". The trace replay compares policy A (the
default, cost-aware fair-share) against policy B (a deliberately naive
alternative) to show *why* the choices matter, in numbers.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Policy:
    name: str
    # queue ordering: "fair" = fair-share between teams within each priority
    # class; "fifo" = plain first-come-first-served within priority class.
    ordering: str
    # node sizing when a launch is needed: "smallest_fit" picks the smallest
    # node type that fits (cost aware); "largest_fit" always takes gpu-l.
    node_choice: str
    # idle reaper: terminate a node with no running jobs after this long.
    idle_timeout_min: float
    # use the cheap interruptible node variants (optional feature).
    use_interruptible: bool = False
    # security constraint: a node hosts one team's jobs at a time.
    enforce_team_isolation: bool = True


POLICY_A = Policy(
    name="A: fair-share, cost-aware",
    ordering="fair",
    node_choice="smallest_fit",
    idle_timeout_min=5.0,
    use_interruptible=False,
    enforce_team_isolation=True,
)

POLICY_B = Policy(
    name="B: naive FIFO, big nodes, slow reaper",
    ordering="fifo",
    node_choice="largest_fit",
    idle_timeout_min=30.0,
    use_interruptible=False,
    enforce_team_isolation=True,
)

POLICIES: dict[str, Policy] = {"A": POLICY_A, "B": POLICY_B}
