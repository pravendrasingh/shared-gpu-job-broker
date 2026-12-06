"""Simulated clock.

All timing in the system flows through this one object. No code anywhere
calls time.sleep() or reads the wall clock for simulation purposes -
advancing the clock *is* what makes the world move. That is what lets a
whole week of the trace replay in under a second.
"""
from __future__ import annotations


class SimClock:
    """A monotonic virtual clock, in seconds."""

    __slots__ = ("now",)

    def __init__(self, start: float = 0.0) -> None:
        self.now = float(start)

    def advance_to(self, t: float) -> None:
        t = float(t)
        if t < self.now:
            raise ValueError(f"clock cannot go backwards: {t} < {self.now}")
        self.now = t
