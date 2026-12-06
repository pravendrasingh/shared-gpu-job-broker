"""Runtime configuration, read from environment variables (12-factor style).

Everything an operator might want to tune lives here; nothing else in the
codebase reads os.environ directly.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

# repo root = .../shared-gpu-job-broker (this file lives in backend/app/)
REPO_ROOT = Path(__file__).resolve().parents[2]


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


@dataclass(frozen=True)
class Settings:
    # --- storage -------------------------------------------------------------
    # SQLite journal file. Use ":memory:" for tests/replay.
    db_path: str

    # --- simulation ----------------------------------------------------------
    # Virtual seconds advanced per real second in live mode. 60 => one
    # simulated minute per real second, so a 1-hour job finishes in 1 minute.
    sim_speed: float
    # Random seed: makes the fake provider deterministic (reproducible demos
    # and tests).
    seed: int
    # Which scheduling policy to run: "A" or "B" (see app/sim/policies.py).
    policy: str

    # --- provider behaviour --------------------------------------------------
    max_nodes: int

    # --- time -----------------------------------------------------------------
    # The real-world instant that virtual second 0 maps to. All API timestamps
    # are rendered relative to this epoch.
    epoch: str  # ISO-8601, e.g. "2025-03-03T00:00:00Z"

    # --- http ------------------------------------------------------------------
    cors_origins: str  # comma separated
    ui_dist: str       # path to the built Angular dashboard (may not exist)


def from_env() -> Settings:
    """Build Settings from the environment with sensible defaults."""
    return Settings(
        db_path=_env("BROKER_DB", str(REPO_ROOT / "var" / "broker.db")),
        sim_speed=float(_env("BROKER_SIM_SPEED", "60")),
        seed=int(_env("BROKER_SEED", "42")),
        policy=_env("BROKER_POLICY", "A"),
        max_nodes=int(_env("BROKER_MAX_NODES", "10")),
        epoch=_env("BROKER_EPOCH", "2025-03-03T00:00:00Z"),
        cors_origins=_env("BROKER_CORS_ORIGINS", "http://localhost:4200"),
        ui_dist=_env(
            "BROKER_UI_DIST",
            str(REPO_ROOT / "frontend" / "dist" / "dashboard" / "browser"),
        ),
    )
