"""FastAPI application factory and the live-mode clock.

Run from the `backend/` directory:

    uvicorn app.main:app --reload

In live mode a background task advances the simulated clock at
BROKER_SIM_SPEED virtual seconds per real second (default 60: one simulated
minute per real second), so jobs visibly progress without any real waiting.
On shutdown the journal is flushed; on next start the broker resumes from
it (jobs, nodes and cost history all survive a restart).
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.api.routes import router
from app.config import Settings, from_env
from app.sim.broker import Broker
from app.sim.policies import POLICIES
from app.store import JournalStore


def _parse_epoch(s: str) -> float:
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    return dt.timestamp()


async def _clock_loop(broker: Broker, speed: float) -> None:
    """Advance the virtual clock in small steps (0.25s real time each)."""
    step = 0.25
    while True:
        await asyncio.sleep(step)
        broker.tick(step * speed)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or from_env()

    # --- build + restore the broker (restart safety) -------------------------
    store = JournalStore(settings.db_path)
    broker = Broker(store, POLICIES[settings.policy], seed=settings.seed)
    restored = broker.restore_from_journal()
    broker.set_epoch(_parse_epoch(settings.epoch), speed=settings.sim_speed)
    if not restored:
        # fresh start: virtual time begins at the epoch
        broker.start_at(0.0)
    broker._flush()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        task = asyncio.create_task(_clock_loop(broker, settings.sim_speed))
        yield
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        broker._flush()
        store.close()

    app = FastAPI(
        title="Northwind GPU Job Broker",
        version="1.0.0",
        description="Shared GPU job placement with cost control. "
                    "See the repository README for the design decisions.",
        lifespan=lifespan,
    )
    app.state.broker = broker

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[o.strip() for o in settings.cors_origins.split(",") if o.strip()],
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(router, prefix="/api")

    @app.get("/healthz")
    def healthz() -> dict:
        return {"status": "ok", "clock": f"{broker.clock.now:.0f}s", "restored": restored}

    # --- serve the built Angular dashboard from the same origin (if present) --
    ui = Path(settings.ui_dist)
    if ui.is_dir():
        app.mount("/", StaticFiles(directory=str(ui), html=True), name="ui")

    return app


app = create_app()
