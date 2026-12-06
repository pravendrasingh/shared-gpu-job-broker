# Shared GPU Job Broker

A full-stack service that brokers a shared GPU pool to several teams: submit
jobs, schedule them onto cloud nodes, charge each team fairly, keep the whole
thing running when the cloud misbehaves, survive restarts, and prove the
scheduling decisions with a trace replay that compares two policies in
numbers.

**Stack:** Python 3.12+ / FastAPI / SQLite (backend), Angular 18 (dashboard).
**No external services.** The cloud provider is a deterministic fake, and the
"clock" is simulated, so the whole system is reproducible from a seed.

---

## Quickstart

```bash
# 1. Backend (from the repo root)
cd backend
python -m pip install -r requirements.txt
python -m pytest tests -q                 # 39 tests, ~8 s

# 2. Run the service (simulated time runs at 60x: 1 real s = 1 simulated min)
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
#   -> API  on http://127.0.0.1:8000/api/...   (OpenAPI at /docs)
#   -> UI  on http://127.0.0.1:8000/  (if the dashboard was built, see step 4)

# 3. Trace replay: run the recorded workload under both policies
python -m app.replay.run --policy both --reports-dir ../reports

# 4. Dashboard (separate terminal)
cd frontend
npm install
npm start                                  # dev server on :4200, proxies /api
#  ... or build once and let FastAPI serve it from :8000:
npm run build
```

**Reset to a clean state:** delete `var/broker.db` (the journal) and restart.

### Configuration (environment variables)

| Variable | Default | Meaning |
|---|---|---|
| `BROKER_DB` | `<repo>/var/broker.db` | SQLite journal path (`:memory:` in tests) |
| `BROKER_SIM_SPEED` | `60` | virtual seconds per real second |
| `BROKER_SEED` | `42` | RNG seed (deterministic provider) |
| `BROKER_POLICY` | `A` | scheduling policy, `A` or `B` |
| `BROKER_MAX_NODES` | `10` | provider's live-node cap |
| `BROKER_EPOCH` | `2025-03-03T00:00:00Z` | wall-clock instant that is virtual second 0 |
| `BROKER_CORS_ORIGINS` | `http://localhost:4200` | comma-separated allow-list |
| `BROKER_UI_DIST` | `<repo>/frontend/dist/dashboard/browser` | built dashboard, served at `/` when present |

---

## Architecture

```
 Angular dashboard (SPA, polls every 2 s)
            |  HTTP  /api/*
 FastAPI  (single event loop - all handlers are `async def`, no locks)
            |
 Broker  (single-threaded event loop over a simulated clock)
   |-- Scheduler        queue order (fair-share / FIFO), best-fit placement,
   |                    node sizing, idle reaper
   |-- FakeCloudProvider  seeded RNG: 4-8 min to ready, ~3% failed launches,
   |                    2-5 min capacity crunches in bursts, 10-node cap
   |-- CostLedger       append-only node-time segments -> any window, any restart
   |-- JournalStore     SQLite WAL, append-only journal (restart safety)
            |
 data/01a_trace.csv --> replay/trace.py (validation, dedupe) --> replay/run.py
```

### Module map

| File | Responsibility |
|---|---|
| `backend/app/domain/models.py` | `Job`, `Node`, states, priorities |
| `backend/app/sim/clock.py` | monotonic simulated clock |
| `backend/app/sim/provider.py` | the fake cloud (pricing, latency, failures, crunch, cap) |
| `backend/app/sim/policies.py` | policy A / policy B definitions |
| `backend/app/sim/scheduler.py` | queue ordering, placement, sizing, reaper |
| `backend/app/sim/cost.py` | segment ledger, reports, reconciliation invariant |
| `backend/app/sim/broker.py` | event loop, state transitions, journaling, restore |
| `backend/app/store.py` | `JournalStore` (SQLite WAL, append-only) |
| `backend/app/api/{schemas,routes}.py` | REST API |
| `backend/app/replay/{trace,run}.py` | trace validation + replay runner + comparison |
| `backend/app/{main,config}.py` | app factory, live clock loop, settings |
| `frontend/src/app/` | dashboard: stat cards, queue, nodes, cost table, submit form |

### The four load-bearing design choices

1. **Simulated clock, event-driven.** Nothing ever `sleep`s. `advance_to(t)`
   pops scheduled events in order; between events time simply flows (nodes
   keep billing — segments are closed lazily, so "time passing" is free).
   Tests run a day of workload in milliseconds; live mode runs at 60x so a
   1-hour job finishes in one minute of real time.
2. **The journal is the source of truth (event sourcing).** Every state
   transition is applied in memory *and* appended to an append-only SQLite
   journal. Restart = replay the journal through the *same* `_apply_*`
   methods used live — one code path, two directions. No "rebuild state"
   special case, no drift between run and restore.
3. **Single-threaded event loop.** All FastAPI handlers are `async def`, so
   they run on the same loop as the background clock task. Every mutation is
   serialized by the loop itself — there are no locks anywhere in the system
   to reason about.
4. **Team isolation.** A node hosts one team's jobs at a time (security
   constraint). This also makes cost attribution clean: an idle node's cost
   has exactly one sensible owner — its last user.

---

## API

| Method | Path | Notes |
|---|---|---|
| `POST` | `/api/jobs` | submit; **idempotent on `client_key`** (201 created / 200 replay) |
| `GET` | `/api/jobs/{id}` | job detail; 404 if unknown |
| `POST` | `/api/jobs/{id}/cancel` | cancel queued *or* running; 409 if already terminal |
| `POST` | `/api/jobs/{id}/complete` | client reports a running job finished; 409 if not running |
| `GET` | `/api/queue` | queued jobs in *scheduler order* with positions |
| `GET` | `/api/nodes` | live nodes: type, GPU occupancy, owning team, cost so far |
| `GET` | `/api/cost` | cost report by `window=30m/24h/7d/all` or explicit `from`/`to` |
| `GET` | `/api/overview` | dashboard snapshot: counts, clock, nodes, totals |
| `GET` | `/healthz` | liveness + whether state was restored from the journal |

Submit body: `{team, gpus (1|2|4|8), estimated_minutes, priority
(low|normal|high), client_key, duration_minutes?}`.

---

## Cost model

* A node bills from the moment it is **launched** (not ready) at its hourly
  price: `gpu-s` (1 GPU) $1.00/h, `gpu-m` (4) $4.50/h, `gpu-l` (8) $8.50/h.
* A team is charged the **GPU share** of the node it actually uses.
* Every node owes a **10-minute minimum** — short-lived nodes (a scheduler
  behaviour, not a team's fault) are topped up by the platform.
* The ledger is an append-only list of **segments**: maximal periods during
  which one node's cost attribution did not change. Reports for any window
  are computed by clipping segments to the window — which is what makes cost
  history trivially restart-safe: it *is* the journal.

**Attribution rules (documented decisions):**

* **Idle cost follows the node's last user.** A team that leaves nodes idle
  pays for that idleness. Nodes no team ever used (failed launches, nodes
  that raced a job) go to the platform.
* **Platform buckets** keep waste that no team caused visible and separate:
  `fragmentation` (unpaid share of a partially used node), `failed_launches`,
  `min_charge`, `unattributed_idle`.
* **Reconciliation invariant** (asserted in tests):
  `total_cost == Σ teams (job + idle) + Σ platform`.

---

## Scheduling policies

| | **A: fair-share, cost-aware** (default) | **B: naive FIFO, big nodes, slow reaper** |
|---|---|---|
| queue order | priority class, then team with least *granted GPU-seconds per waiting job* | priority class, then arrival |
| node sizing | smallest type that fits | always `gpu-l` (8 GPU) |
| idle reaper | 5 min | 30 min |

Both policies place by **best fit** (node with the least remaining headroom,
so big jobs keep finding homes), and both keep a warm node alive when a
queued job could use it right now — re-launching would cost 4–8 minutes and
money anyway.

Fair-share in one line: within a priority class, the team whose *deficit per
waiting job* is largest goes next. New teams (0 granted) are never starved; a
team that is already consuming the cluster sees its queued jobs sink. Ties
fall back to arrival order, so a team's own jobs stay FIFO.

**High priority = queue ordering only, no preemption.** Preempting a GPU job
costs a checkpoint + restart, and the brief requires the service to keep
running through provider trouble — the cleanest way to guarantee that is to
not yank jobs off nodes at all.

---

## Trace replay: data problems found & results

### What was wrong with `data/01a_trace.csv` (494 rows)

| Problem | Count | Handling |
|---|---|---|
| non-UTC timestamps | 15 | normalized to UTC before ordering |
| out-of-order rows | 15 | sorted by normalized timestamp (replay is time-ordered) |
| exact duplicate rows | 14 | suppressed: replay derives `client_key = SHA1(normalized row)`, so duplicates hit the **same idempotency path** as API retries — first occurrence wins |
| invalid `gpus` (3 on line 88, 16 on line 393) | 2 | **rejected with a reason**, reported in the output, never silently dropped |

494 rows → 2 rejected → 492 valid → 14 duplicate rows suppressed →
**478 unique jobs**. The replay prints all of these counts, so the data
handling is auditable, not a black box.

### Results (same trace, seed 42, ~6.7 simulated days)

| Metric | **A**: fair-share, smallest-fit, 5m reaper | **B**: FIFO, gpu-l, 30m reaper |
|---|---:|---:|
| **total cost** | **$3,027.83** | **$4,230.23** |
| idle cost (teams) | $59.51 | $366.65 |
| fragmentation | $614.65 | $1,521.79 |
| failed launches | $6.50 (8 nodes) | $6.38 (3 nodes) |
| min charge | $0.21 | $0.00 |
| unattributed idle | $88.80 | $114.04 |
| nodes launched | 181 | 85 |
| wait p50 / p95 (min) | 6.1 / 129.9 | 0.0 / 57.4 |
| vision wait p95 (min) | **136.5** | **61.5** |

Per-team totals under A: speech $1,071.30, vision $427.96, nlp $414.76,
platform $216.46, forecast $187.20.

### Reading the numbers

* **A is ~28% cheaper.** Its levers: smallest-fit buys only what is needed
  (fragmentation $615 vs $1,522), the 5-minute reaper kills idle nodes fast
  (idle $59 vs $367), and fair-share stops any one team from hogging the pool.
* **B's advantage is latency, and the reason is structural.** The trace's
  dominant workload is **vision: 211 one-GPU jobs** (a big burst). Under A's
  smallest-fit, each of them wants a 1-GPU `gpu-s` node — with the 10-node
  cap that is **10 concurrent jobs**, so the burst serializes (vision p50
  51 min, p95 136 min). Under B, every node is 8 GPU, so the cap provides
  80 concurrent slots and the burst rides through (p95 61 min, p50 0).
* **The honest trade-off:** when one team's burst is the workload and the
  node cap is the binding constraint, naive big nodes buy tail latency — at
  roughly **$1,200/week** of idle + fragmentation. If jobs can wait, or the
  cap rises, or sizing becomes batch-aware (below), fair-share smallest-fit
  is clearly cheaper.
* **A's $88.80 unattributed idle is a documented inefficiency** (~3%): nodes
  that became ready *after* their job had already been placed on another
  node that freed up first — a launch race. Fixable with a launch budget
  (see "cut list").

Re-run any time: `python -m app.replay.run --policy both --reports-dir ../reports`
(writes `reports/replay_A.json`, `replay_B.json`, `compare.json`).

---

## Restart safety

Stop the process at any moment, start it again: the journal is replayed
through the same `_apply_*` transitions, the simulated clock resumes from the
journal's high-water mark (never backwards), pending events (node ready,
job end, reaper, launch retries) are rescheduled from current state, and the
RNG + provider state are restored too — so the fake cloud behaves exactly as
it would have without the restart.

Verified end-to-end (not just in unit tests): submitted jobs, observed two
failed launches auto-retry, then stopped and restarted the server mid-state —
all jobs, node history, and the entire cost report came back **byte-identical**.

---

## Decision log (the "why" behind the choices)

1. **Event-sourced journal over a state DB.** Restoring "the state" means
   re-running the same code that produced it; there is no second serializer
   to drift out of sync. The price — O(events) startup — is irrelevant at
   this scale.
2. **Idempotency via client key, shared by API and replay.** The API trusts
   the client's `client_key`; the replay *derives* it from the normalized
   row. One mechanism handles both human retries and duplicate trace rows.
3. **Failed launches are billed and visible** (`failed_launches` bucket),
   and the broker immediately relaunches for the waiting job. The cloud
   failing is a normal operating condition, not an edge case.
4. **Crunches are honored with a per-node-type 60 s cooldown** (requirement:
   keep working when capacity is unavailable) instead of busy-retrying the
   provider.
5. **10-minute minimum charge goes to the platform bucket**: it punishes
   short-lived nodes, which is a scheduler behaviour — charging a team for
   it would be unfair.
6. **Interruptible nodes are implemented but unused** in both comparison
   policies: 35% of the price, a per-minute ~5%-per-node-hour coin flip
   reclaims them with a 2-minute grace, and running jobs are re-queued
   (work is lost and reruns). Exercised by broker tests; off by default
   because the trace has no spot-price signal to make them worth the
   requeue churn.

---

## Testing

`cd backend && python -m pytest tests -q` — **39 tests, ~8 s**:

* **provider** — determinism under a seed, ready window, 3% failure path,
  crunch bursts, 10-node cap.
* **scheduler** — placement, team isolation, best-fit, fair-share ordering
  (new teams never starve), reaper "keep a warm node" rule.
* **broker** — full job lifecycle, idempotency, cancel/complete, cost
  reconciliation invariant, interrupt → requeue.
* **restart** — replay the journal into a fresh broker: state, pending
  events, and cost history identical.
* **API** — every endpoint and its status codes (201/200 idempotency, 404,
  409, 422) via FastAPI `TestClient`.
* **replay** — full trace under both policies with hard invariants: exact
  data counts (15/15/14/2), terminal-state completeness, cost reconciliation.

A live-server E2E pass (submit / cancel / idempotency / error codes,
failed-launch retry, reaper timing, stop-restart with state) caught one real
bug during development: the cost report only counted *closed* ledger
segments, so live reports while nodes were running showed no team cost.
Fixed by extending open segments to the window's end; the replay reports are
unchanged by the fix (a replay is settled before reporting).

---

## What I cut, and what I'd do next

* **Batch-aware node sizing** — if a team's queue holds several jobs that
  would fit together, launch one bigger node instead of several small ones.
  This alone would fix most of policy A's vision-burst tail *and* cut
  fragmentation. The cleanest next feature.
* **Launch budget / admission control** — don't launch a node if a queued
  job could plausibly land on a node that's about to free up. Kills the
  launch-race idle (~3% of cost).
* **Journal compaction** — checkpoint deltas so startup isn't O(all events).
  Irrelevant at this scale, necessary at real scale.
* **Push instead of poll** — SSE/WebSocket for the dashboard (currently a
  2-second poll, which is honestly fine for an ops page).
* **Per-team authN/authZ** (team is a free-form string today), multi-region
  provider, autoscaled node cap, a `/metrics` endpoint.

---

## Repository layout

```
backend/            FastAPI service (run from this directory)
  app/              config, domain, sim/{clock,provider,policies,scheduler,cost,broker},
                    store, api, replay, main
  tests/            39 tests (provider, scheduler, broker, restart, api, replay)
data/01a_trace.csv  the recorded workload (494 rows, problems included)
frontend/           Angular 18 dashboard (stat cards, queue, nodes, cost, submit)
reports/            generated replay outputs (replay_A/B.json, compare.json)
var/                runtime journal (git-ignored; delete for a fresh start)
```

## Tooling note

Built with AI-assisted tooling (Kilo CLI): I drove the architecture, the
decision log above, and the review of every generated line; the code is
written to be explainable in an interview — small modules, one pattern
(event sourcing) doing the heavy lifting, and every number in this README
reproduces with the commands above.
