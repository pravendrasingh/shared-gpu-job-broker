"""Tests for the fake cloud provider: start-up delays, the 3% failures,
bursty capacity problems and the 10-node limit."""
from __future__ import annotations

import random

import pytest

from app.sim.provider import (
    CRUNCH_DURATION_RANGE,
    LAUNCH_FAIL_AFTER_SECONDS,
    READY_DELAY_RANGE,
    CapacityUnavailable,
    FakeCloudProvider,
)


def test_ready_delay_is_4_to_8_minutes():
    p = FakeCloudProvider(random.Random(1))
    seen = 0
    for i in range(200):
        at = float(i * 60)
        try:
            plan = p.plan_launch(at, f"n{i}", "gpu-m", 0)
        except CapacityUnavailable:
            continue  # capacity crunch: the broker would retry, not test the delay
        if plan.ready_at is not None:
            seen += 1
            assert READY_DELAY_RANGE[0] <= plan.ready_at - at <= READY_DELAY_RANGE[1]
    assert seen > 0  # not everything failed


def test_failed_launches_are_rare_and_reported_at_15_minutes():
    p = FakeCloudProvider(random.Random(7))
    plans = []  # (attempt_time, plan)
    at = 0.0
    while len(plans) < 1000:
        try:
            plans.append((at, p.plan_launch(at, f"n{len(plans)}", "gpu-s", 0)))
        except CapacityUnavailable:
            at += 3600.0  # step over the crunch
    failed = [(t, x) for t, x in plans if x.fail_at is not None]
    assert failed, "expected some failed launches with this seed"
    for t, f in failed:
        assert f.ready_at is None
        assert f.fail_at - t == LAUNCH_FAIL_AFTER_SECONDS  # reported at +15 min
    # ~3%: loose bounds keep the test stable across stdlib RNG versions
    assert 0.01 <= len(failed) / len(plans) <= 0.06


def test_max_live_nodes_limit():
    p = FakeCloudProvider(random.Random(1))
    with pytest.raises(CapacityUnavailable):
        p.plan_launch(0.0, "n", "gpu-s", p.max_nodes)


def test_capacity_problems_come_in_bursts():
    p = FakeCloudProvider(random.Random(3))
    p._crunch_until = 300.0  # pretend a crunch is active until t=300
    with pytest.raises(CapacityUnavailable):
        p.plan_launch(100.0, "n", "gpu-s", 0)
    with pytest.raises(CapacityUnavailable):
        p.plan_launch(200.0, "n", "gpu-s", 0)
    # after the crunch, launches work again (absent a fresh, unlikely crunch)
    p._crunch_until = -1.0
    for s in range(50):
        rng = random.Random(s)
        fresh = FakeCloudProvider(rng)
        fresh._crunch_until = -1.0
        rng.random = lambda: 0.99  # make the "new crunch" coin always lose
        plan = fresh.plan_launch(0.0, "n", "gpu-s", 0)
        assert plan.fail_at is not None or plan.ready_at is not None


def test_crunch_duration_is_2_to_5_minutes():
    p = FakeCloudProvider(random.Random(5))
    rng = random.Random(11)
    p.rng = rng
    rng.random = lambda: 0.01  # force the crunch coin to win
    p._crunch_until = -1.0
    p.plan_launch(0.0, "n", "gpu-s", 0)
    assert CRUNCH_DURATION_RANGE[0] <= p._crunch_until - 0.0 <= CRUNCH_DURATION_RANGE[1]


def test_deterministic_under_seed():
    a = FakeCloudProvider(random.Random(99))
    b = FakeCloudProvider(random.Random(99))

    def attempt(p, i):
        try:
            plan = p.plan_launch(float(i * 60), f"n{i}", "gpu-l", 0)
            return ("ok", plan.ready_at, plan.fail_at)
        except CapacityUnavailable:
            return ("crunch", None, None)

    for i in range(30):
        assert attempt(a, i) == attempt(b, i)
