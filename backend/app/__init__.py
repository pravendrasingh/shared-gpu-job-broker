"""Job Broker - the Northwind shared GPU job scheduling service.

Package layout (one module, one job - keep it easy to explain):

    domain/   enums + dataclasses: Job, Node, states
    sim/      the simulation: clock, fake cloud provider, scheduler,
              policies, cost ledger, and the Broker (the event loop)
    store.py  append-only SQLite journal (restart safety)
    api/      FastAPI routes + schemas
    replay/   trace loading, replay runner, analysis
"""
