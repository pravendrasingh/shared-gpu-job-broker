"""HTTP API tests through FastAPI's TestClient."""
from __future__ import annotations

import pytest

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


@pytest.fixture
def client(tmp_path):
    settings = Settings(
        db_path=str(tmp_path / "api.db"),
        sim_speed=1.0,
        seed=42,
        policy="A",
        max_nodes=10,
        epoch="2025-03-03T00:00:00Z",
        cors_origins="http://localhost:4200",
        ui_dist="/nonexistent",
    )
    app = create_app(settings)
    with TestClient(app) as c:
        yield c


def test_health(client):
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


def test_submit_and_get_job(client):
    r = client.post("/api/jobs", json={
        "team": "vision", "gpus": 1, "estimated_minutes": 30,
        "priority": "normal", "client_key": "k1",
    })
    assert r.status_code == 201
    body = r.json()
    assert body["state"] in ("queued", "running")
    assert body["wait_minutes"] >= 0
    r2 = client.get(f"/api/jobs/{body['id']}")
    assert r2.status_code == 200
    assert r2.json()["id"] == body["id"]


def test_duplicate_client_key_is_idempotent(client):
    payload = {"team": "vision", "gpus": 1, "estimated_minutes": 30,
               "priority": "normal", "client_key": "same-key"}
    r1 = client.post("/api/jobs", json=payload)
    r2 = client.post("/api/jobs", json=payload)
    assert r1.status_code == 201
    assert r2.status_code == 200
    assert r1.json()["id"] == r2.json()["id"]


def test_invalid_gpu_count_rejected(client):
    for bad in (3, 16, 0):
        r = client.post("/api/jobs", json={
            "team": "vision", "gpus": bad, "estimated_minutes": 30,
            "priority": "normal", "client_key": f"bad-{bad}",
        })
        assert r.status_code == 422, f"gpus={bad} must be rejected"


def test_cancel_flow(client):
    jid = client.post("/api/jobs", json={
        "team": "speech", "gpus": 1, "estimated_minutes": 30,
        "priority": "normal", "client_key": "c1",
    }).json()["id"]
    r = client.post(f"/api/jobs/{jid}/cancel")
    assert r.status_code == 200
    assert r.json()["state"] == "cancelled"
    r2 = client.post(f"/api/jobs/{jid}/cancel")
    assert r2.status_code == 409  # already terminal


def test_missing_job_404(client):
    assert client.get("/api/jobs/nope").status_code == 404
    assert client.post("/api/jobs/nope/cancel").status_code == 404


def test_queue_nodes_cost_overview_shapes(client):
    client.post("/api/jobs", json={
        "team": "vision", "gpus": 4, "estimated_minutes": 30,
        "priority": "high", "client_key": "s1",
    })
    q = client.get("/api/queue").json()
    assert isinstance(q, list)
    for i, item in enumerate(q, start=1):
        assert item["position"] == i

    n = client.get("/api/nodes").json()
    assert isinstance(n, list)
    if n:
        assert n[0]["gpus"] >= n[0]["used_gpus"]
        assert n[0]["type"] in ("gpu-s", "gpu-m", "gpu-l")

    c = client.get("/api/cost", params={"window": "all"}).json()
    assert set(c) == {"from", "to", "teams", "platform", "total_cost"}
    assert set(c["platform"]) == {"fragmentation", "failed_launches", "min_charge",
                                  "unattributed_idle"}

    o = client.get("/api/overview").json()
    assert set(o) == {"clock", "speed", "policy", "counts", "nodes", "cost"}
    assert o["counts"]["queued"] + o["counts"]["running"] >= 0


def test_cost_window_parsing(client):
    # numeric windows in m/h/d must be accepted
    for w in ("30m", "1h", "24h", "48h", "7d"):
        r = client.get("/api/cost", params={"window": w})
        assert r.status_code == 200, (w, r.text)
    # anything else is rejected
    for w in ("xx", "12", "h", "1.5h"):
        assert client.get("/api/cost", params={"window": w}).status_code == 422
