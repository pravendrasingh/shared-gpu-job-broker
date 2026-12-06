"""Fake cloud provider.

Behaves like the provider described in the brief:

* node prices:  gpu-s (1 GPU) $1.00/h, gpu-m (4) $4.50/h, gpu-l (8) $8.50/h
* a launch takes 4-8 minutes to become ready
* ~3% of launches never become ready (reported as failed at launch + 15 min)
* capacity problems come in *bursts*: when the provider enters a "crunch",
  every launch is rejected until the crunch ends (2-5 minutes)
* at most 10 nodes alive at once
* billing starts at the moment of launch (the broker does the billing)
* interruptible variants cost 35% and can be reclaimed (see Broker)

Deterministic under a seeded RNG, so demos and tests are reproducible.
"""
from __future__ import annotations

import random
from dataclasses import dataclass

# (gpus, price per hour) - from the brief
NODE_TYPES: dict[str, tuple[int, float]] = {
    "gpu-s": (1, 1.00),
    "gpu-m": (4, 4.50),
    "gpu-l": (8, 8.50),
}

INTERRUPTIBLE_PRICE_FACTOR = 0.35      # 35% of the on-demand price
MIN_BILLING_SECONDS = 600              # 10-minute minimum per node
LAUNCH_FAIL_AFTER_SECONDS = 900        # failed launches reported after 15 minutes
READY_DELAY_RANGE = (240.0, 480.0)     # 4-8 minutes
LAUNCH_FAIL_PROB = 0.03                # 3% of launches never become ready
CRUNCH_PROB_PER_LAUNCH = 0.02          # chance a launch starts a capacity crunch
CRUNCH_DURATION_RANGE = (120.0, 300.0) # a crunch lasts 2-5 minutes
MAX_LIVE_NODES = 10


class CapacityUnavailable(Exception):
    """The provider has no capacity to give right now.

    The caller must keep working (brief requirement 2) and may retry later.
    """


@dataclass
class LaunchPlan:
    """What the provider promises for one launch.

    The broker schedules the matching events (ready / failed) from these
    planned times - the provider "reports" at those moments.
    """

    node_id: str
    ready_at: float | None  # None if this launch will fail
    fail_at: float | None   # None if the launch will succeed


class FakeCloudProvider:
    """The stand-in cloud. Owns no nodes - the broker does; it only plans
    launches and (via its hidden state) decides which ones fail."""

    def __init__(self, rng: random.Random, max_nodes: int = MAX_LIVE_NODES) -> None:
        self.rng = rng
        self.max_nodes = max_nodes
        self._crunch_until: float = -1.0  # virtual time until which launches are refused

    # --- persistence (survives restarts with the rest of the broker) ---------
    def snapshot(self) -> dict:
        return {"crunch_until": self._crunch_until}

    def restore(self, state: dict) -> None:
        self._crunch_until = float(state.get("crunch_until", -1.0))

    # --- the one method the broker calls --------------------------------------
    def plan_launch(self, at: float, node_id: str, node_type: str, alive_nodes: int) -> LaunchPlan:
        """Decide what a launch at virtual time `at` will do.

        Raises CapacityUnavailable when the provider cannot give a node:
        either the 10-node limit is hit, or a capacity crunch is active.
        """
        if node_type not in NODE_TYPES:
            raise ValueError(f"unknown node type {node_type!r}")
        if alive_nodes >= self.max_nodes:
            raise CapacityUnavailable("maximum live nodes reached")
        if at < self._crunch_until:
            raise CapacityUnavailable("provider capacity crunch")

        # With low probability this launch *starts* a new crunch: all
        # subsequent launches fail for the next 2-5 minutes (bursty failures).
        if self.rng.random() < CRUNCH_PROB_PER_LAUNCH:
            self._crunch_until = at + self.rng.uniform(*CRUNCH_DURATION_RANGE)

        if self.rng.random() < LAUNCH_FAIL_PROB:
            # the node will never become ready; the provider says so at +15 min
            return LaunchPlan(node_id, ready_at=None, fail_at=at + LAUNCH_FAIL_AFTER_SECONDS)

        return LaunchPlan(
            node_id,
            ready_at=at + self.rng.uniform(*READY_DELAY_RANGE),
            fail_at=None,
        )
