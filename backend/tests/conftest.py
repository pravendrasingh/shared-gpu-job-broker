"""Shared fixtures: an in-memory broker ready to simulate."""
from __future__ import annotations

import pytest

from app.domain.models import Priority
from app.sim.broker import Broker
from app.sim.policies import POLICY_A
from app.store import JournalStore


@pytest.fixture
def broker():
    # seed 7: its first ~10 launches all succeed, so unit tests exercise the
    # happy path deterministically (failure paths are tested explicitly)
    b = Broker(JournalStore(":memory:"), POLICY_A, seed=7)
    b.set_epoch(1_740_000_000.0)  # 2025-02-19T19:33:20Z - arbitrary fixed epoch
    b.start_at(0.0)
    b._flush()
    yield b
    b.store.close()


def submit(b: Broker, team: str = "vision", gpus: int = 1, est: float = 30.0,
           prio: str = "normal", key: str | None = None) -> object:
    """Convenience: submit one job and return it."""
    job, _created = b.submit(
        team=team, gpus=gpus, est_minutes=est,
        priority=Priority(prio), client_key=key or f"k-{len(b.jobs)}",
    )
    return job


def wait_ready(b: Broker, margin_min: float = 9.0) -> None:
    """Advance past the worst-case node start-up time (8 min) plus margin."""
    b.advance_to(b.clock.now + margin_min * 60.0)
