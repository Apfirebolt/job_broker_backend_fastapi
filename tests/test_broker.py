import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import subprocess
import sys
from threading import Barrier, Event, Lock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from cloud import services as cloud_services
from cloud.models import Node
from cloud.router import router as cloud_router
from config.db import Base, get_db
from auth.jwt import get_current_user
from auth.schema import TokenData
from jobs.models import Job
from jobs import db as jobs_db
from jobs.router import router as jobs_router
from jobs.schema import JobCreate


@pytest.fixture
def broker(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    app = FastAPI()
    app.include_router(jobs_router)
    app.include_router(cloud_router)

    def override_db():
        with session_factory() as session:
            yield session

    def mock_current_user():
        return TokenData(email="test@example.com", id=1)

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = mock_current_user
    now = datetime(2025, 3, 3, tzinfo=timezone.utc)
    monkeypatch.setattr(cloud_services, "utcnow", lambda: now)
    monkeypatch.setattr(cloud_services, "_start_capacity_burst", lambda: False)
    monkeypatch.setattr(cloud_services.random, "random", lambda: 0.5)
    monkeypatch.setattr(cloud_services.random, "uniform", lambda lower, upper: 4.0)
    with TestClient(app) as client:
        yield client, session_factory, now
    engine.dispose()


def test_submit_duplicate_get_and_cancel_job(broker):
    client, _, _ = broker
    submission = {"team": "vision", "gpus": 4, "estimated_minutes": 60,
                  "priority": "high", "idempotency_key": "job-1"}
    first = client.post("/api/jobs", json=submission)
    assert first.status_code == 201
    job = first.json()
    assert job["status"] == "queued"
    duplicate = client.post("/api/jobs", json=submission)
    assert duplicate.status_code == 200
    assert duplicate.json()["id"] == job["id"]
    assert client.get(f"/api/jobs/{job['id']}").json()["team"] == "vision"
    cancelled = client.post(f"/api/jobs/{job['id']}/cancel")
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    assert client.post(f"/api/jobs/{job['id']}/cancel").status_code == 400


def test_concurrent_idempotent_submissions_return_same_job(tmp_path, monkeypatch):
    database = create_engine(f"sqlite:///{tmp_path / 'idempotency.sqlite'}")
    Base.metadata.create_all(database)
    sessions = sessionmaker(bind=database, autoflush=False)
    barrier = Barrier(2)
    lock = Lock()
    lookup_count = 0
    original_lookup = jobs_db.get_job_by_idempotency_key

    def synchronized_lookup(session, key):
        nonlocal lookup_count
        result = original_lookup(session, key)
        with lock:
            lookup_count += 1
            initial_lookup = lookup_count <= 2
        if initial_lookup:
            barrier.wait(timeout=5)
        return result

    def submit():
        with sessions() as session:
            job, created = jobs_db.create_job(session, JobCreate(
                team="vision", gpus=1, estimated_minutes=10, idempotency_key="same-key"
            ))
            return job.id, created

    monkeypatch.setattr(jobs_db, "get_job_by_idempotency_key", synchronized_lookup)
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: submit(), range(2)))
    assert results[0][0] == results[1][0]
    assert sorted(created for _, created in results) == [False, True]
    with sessions() as session:
        assert session.query(Job).count() == 1
    database.dispose()


def test_idempotency_key_survives_cancellation_and_delete_attempt(broker):
    client, _, _ = broker
    request = {"team": "vision", "gpus": 1, "estimated_minutes": 10, "idempotency_key": "keep"}
    job_id = client.post("/api/jobs", json=request).json()["id"]
    assert client.post(f"/api/jobs/{job_id}/cancel").status_code == 200
    assert client.delete(f"/api/jobs/{job_id}").status_code == 409
    assert client.post("/api/jobs", json=request).json()["id"] == job_id


@pytest.mark.parametrize("overrides", [
    {"team": "   "}, {"team": "x" * 101}, {"idempotency_key": ""},
    {"estimated_minutes": -1}, {"actual_minutes": -1}, {"outcome": "unknown"},
    {"submitted_at": "2025-03-03T00:00:00"},
])
def test_invalid_submission_fields_are_rejected(broker, overrides):
    client, _, _ = broker
    request = {"team": "vision", "gpus": 1, "estimated_minutes": 10}
    request.update(overrides)
    assert client.post("/api/jobs", json=request).status_code == 422


def test_node_readiness_and_minimum_billing(broker, monkeypatch):
    client, _, now = broker
    response = client.post("/api/nodes", json={"node_type": "gpu-m"})
    assert response.status_code == 201
    node = response.json()
    assert node["status"] == "launching"
    assert node["total_gpus"] == 4
    monkeypatch.setattr(cloud_services, "utcnow", lambda: now + timedelta(minutes=5))
    node = client.get(f"/api/nodes/{node['id']}").json()
    assert node["status"] == "ready"
    terminated = client.delete(f"/api/nodes/{node['id']}")
    assert terminated.status_code == 200
    assert terminated.json()["status"] == "terminated"
    assert terminated.json()["total_cost"] == pytest.approx(0.75)


@pytest.mark.parametrize("gpus,node_type", [(1, "gpu-s"), (2, "gpu-m"), (4, "gpu-m"), (8, "gpu-l")])
def test_app_lifespan_launches_smallest_node_for_submitted_job(broker, monkeypatch, gpus, node_type):
    from main import app
    from scheduler import engine, worker

    _, session_factory, now = broker
    submitted = Event()
    completed = Event()
    tick_count = 0

    def run_tick():
        nonlocal tick_count
        if not submitted.wait(timeout=3):
            return
        tick_time = now if tick_count == 0 else now + timedelta(minutes=4)
        engine.broker_tick(tick_time)
        tick_count += 1
        if tick_count >= 2:
            completed.set()

    def override_db():
        with session_factory() as session:
            yield session

    monkeypatch.setattr(engine, "SessionLocal", session_factory)
    monkeypatch.setattr(worker, "broker_tick", run_tick)
    monkeypatch.setattr(worker, "TICK_INTERVAL_SECONDS", 0.01)
    monkeypatch.setitem(app.dependency_overrides, get_db, override_db)
    with TestClient(app) as client:
        response = client.post("/api/jobs", json={
            "team": "vision", "gpus": gpus, "estimated_minutes": 30,
            "submitted_at": now.isoformat(),
        })
        assert response.status_code == 201
        submitted.set()
        assert completed.wait(timeout=3), "Scheduler did not complete two ticks"
        with session_factory() as session:
            node = session.query(Node).one()
            job = session.get(Job, response.json()["id"])
            assert node.node_type == node_type
            assert node.status == "ready"
            assert job.status == "running"
            assert job.node_id == node.id


def test_scheduler_launches_once_and_starts_queued_job(broker, monkeypatch):
    from scheduler import engine

    client, session_factory, now = broker
    monkeypatch.setattr(engine, "SessionLocal", session_factory)
    job_id = client.post("/api/jobs", json={
        "team": "vision", "gpus": 2, "estimated_minutes": 30,
        "submitted_at": now.isoformat(),
    }).json()["id"]
    engine.broker_tick(now)
    engine.broker_tick(now + timedelta(minutes=1))
    with session_factory() as session:
        nodes = session.query(Node).all()
        assert len(nodes) == 1
        assert nodes[0].node_type == "gpu-m"
        assert nodes[0].status == "launching"
        assert session.get(Job, job_id).status == "queued"
    engine.broker_tick(now + timedelta(minutes=4))
    with session_factory() as session:
        node = session.query(Node).one()
        job = session.get(Job, job_id)
        assert node.status == "ready"
        assert node.used_gpus == 2
        assert job.status == "running"
        assert job.node_id == node.id


def test_scheduler_limits_nodes_and_reuses_finished_capacity(broker, monkeypatch):
    from scheduler import engine

    client, session_factory, now = broker
    monkeypatch.setattr(engine, "SessionLocal", session_factory)
    job_ids = []
    for job_number in range(11):
        response = client.post("/api/jobs", json={
            "team": "vision", "gpus": 8, "estimated_minutes": 1,
            "submitted_at": (now + timedelta(seconds=job_number)).isoformat(),
        })
        assert response.status_code == 201
        job_ids.append(response.json()["id"])

    engine.broker_tick(now + timedelta(seconds=11))
    engine.broker_tick(now + timedelta(minutes=1))
    with session_factory() as session:
        assert session.query(Node).count() == 10
        assert all(session.get(Job, job_id).status == "queued" for job_id in job_ids)

    engine.broker_tick(now + timedelta(minutes=4, seconds=11))
    with session_factory() as session:
        assert session.query(Node).count() == 10
        assert sum(session.get(Job, job_id).status == "running" for job_id in job_ids) == 10
        assert session.get(Job, job_ids[-1]).status == "queued"

    engine.broker_tick(now + timedelta(minutes=5, seconds=11))
    with session_factory() as session:
        assert session.query(Node).count() == 10
        assert session.get(Job, job_ids[-1]).status == "running"
        assert sum(session.get(Job, job_id).status == "succeeded" for job_id in job_ids) == 10


def test_scheduler_counts_launching_capacity_by_team(broker, monkeypatch):
    from scheduler import engine

    client, session_factory, now = broker
    monkeypatch.setattr(engine, "SessionLocal", session_factory)
    client.post("/api/nodes", json={"node_type": "gpu-m"})
    for team in ("vision", "vision", "speech"):
        client.post("/api/jobs", json={
            "team": team, "gpus": 2, "estimated_minutes": 30,
            "submitted_at": now.isoformat(),
        })
    engine.broker_tick(now)
    engine.broker_tick(now + timedelta(minutes=1))
    with session_factory() as session:
        nodes = session.query(Node).all()
        assert len(nodes) == 2
        assert all(node.status == "launching" for node in nodes)


def test_fair_placement_rebalances_between_teams(broker, monkeypatch):
    from scheduler import engine

    client, session_factory, now = broker
    monkeypatch.setattr(engine, "SessionLocal", session_factory)
    for _ in range(2):
        client.post("/api/nodes", json={"node_type": "gpu-s"})
    jobs = []
    for index, team in enumerate(("vision", "vision", "speech")):
        jobs.append(client.post("/api/jobs", json={
            "team": team, "gpus": 1, "estimated_minutes": 30,
            "submitted_at": (now + timedelta(seconds=index)).isoformat(),
        }).json()["id"])
    engine.broker_tick(now + timedelta(minutes=4))
    with session_factory() as session:
        assert [session.get(Job, job_id).status for job_id in jobs] == ["running", "queued", "running"]


def test_waiting_low_priority_job_ages_ahead_of_new_high_priority(broker, monkeypatch):
    from scheduler import engine

    client, session_factory, now = broker
    monkeypatch.setattr(engine, "SessionLocal", session_factory)
    client.post("/api/nodes", json={"node_type": "gpu-s"})
    old_job = client.post("/api/jobs", json={
        "team": "vision", "gpus": 1, "estimated_minutes": 30,
        "priority": "low", "submitted_at": now.isoformat(),
    }).json()["id"]
    new_job = client.post("/api/jobs", json={
        "team": "speech", "gpus": 1, "estimated_minutes": 30,
        "priority": "high", "submitted_at": (now + timedelta(minutes=64)).isoformat(),
    }).json()["id"]
    engine.broker_tick(now + timedelta(minutes=65))
    with session_factory() as session:
        assert session.get(Job, old_job).status == "running"
        assert session.get(Job, new_job).status == "queued"


def test_high_priority_does_not_preempt_running_job(broker, monkeypatch):
    from scheduler import engine

    client, session_factory, now = broker
    monkeypatch.setattr(engine, "SessionLocal", session_factory)
    node_id = client.post("/api/nodes", json={"node_type": "gpu-s"}).json()["id"]
    first = client.post("/api/jobs", json={
        "team": "vision", "gpus": 1, "estimated_minutes": 30,
        "priority": "low", "submitted_at": now.isoformat(),
    }).json()["id"]
    engine.broker_tick(now + timedelta(minutes=4))
    second = client.post("/api/jobs", json={
        "team": "speech", "gpus": 1, "estimated_minutes": 30,
        "priority": "high", "submitted_at": (now + timedelta(minutes=5)).isoformat(),
    }).json()["id"]
    engine.broker_tick(now + timedelta(minutes=5))
    with session_factory() as session:
        assert session.get(Job, first).status == "running"
        assert session.get(Job, first).node_id == node_id
        assert session.get(Job, second).status == "queued"


@pytest.mark.parametrize("outcome", ["succeeded", "failed", "cancelled"])
def test_simulated_terminal_outcomes_release_capacity(broker, monkeypatch, outcome):
    from scheduler import engine

    client, session_factory, now = broker
    monkeypatch.setattr(engine, "SessionLocal", session_factory)
    node_id = client.post("/api/nodes", json={"node_type": "gpu-m"}).json()["id"]
    job_id = client.post("/api/jobs", json={
        "team": "vision", "gpus": 2, "estimated_minutes": 30,
        "actual_minutes": 1, "outcome": outcome, "submitted_at": now.isoformat(),
    }).json()["id"]
    engine.broker_tick(now + timedelta(minutes=4))
    engine.broker_tick(now + timedelta(minutes=5))
    with session_factory() as session:
        job = session.get(Job, job_id)
        node = session.get(Node, node_id)
        assert job.status == outcome
        assert job.gpu_hours == pytest.approx(2 / 60)
        assert node.used_gpus == 0
        assert node.assigned_team is None


def test_idle_reaper_uses_configured_timeout(broker, monkeypatch):
    from scheduler import engine

    client, session_factory, now = broker
    monkeypatch.setattr(engine, "SessionLocal", session_factory)
    monkeypatch.setattr(engine, "IDLE_REAPER_MINUTES", 2)
    node_id = client.post("/api/nodes", json={"node_type": "gpu-s"}).json()["id"]
    engine.broker_tick(now + timedelta(minutes=4))
    engine.broker_tick(now + timedelta(minutes=6))
    with session_factory() as session:
        assert session.get(Node, node_id).status == "ready"
    engine.broker_tick(now + timedelta(minutes=6, seconds=1))
    with session_factory() as session:
        assert session.get(Node, node_id).status == "terminated"


def test_scheduler_replaces_failed_launch(broker, monkeypatch):
    from scheduler import engine

    client, session_factory, now = broker
    monkeypatch.setattr(engine, "SessionLocal", session_factory)
    monkeypatch.setattr(cloud_services.random, "random", lambda: 0.01)
    job_id = client.post("/api/jobs", json={
        "team": "vision", "gpus": 1, "estimated_minutes": 30,
        "submitted_at": now.isoformat(),
    }).json()["id"]
    engine.broker_tick(now)
    monkeypatch.setattr(cloud_services.random, "random", lambda: 0.5)
    engine.broker_tick(now + timedelta(minutes=15))
    with session_factory() as session:
        assert sorted(node.status for node in session.query(Node).all()) == ["failed", "launching"]
        assert session.get(Job, job_id).status == "queued"
    engine.broker_tick(now + timedelta(minutes=19))
    with session_factory() as session:
        assert session.get(Job, job_id).status == "running"


def test_capacity_burst_preserves_queue_and_running_jobs(broker, monkeypatch):
    from cloud.models import ProviderState
    from scheduler import engine

    client, session_factory, now = broker
    monkeypatch.setattr(engine, "SessionLocal", session_factory)
    first = client.post("/api/jobs", json={
        "team": "vision", "gpus": 1, "estimated_minutes": 2,
        "submitted_at": now.isoformat(),
    }).json()["id"]
    engine.broker_tick(now)
    engine.broker_tick(now + timedelta(minutes=4))
    second = client.post("/api/jobs", json={
        "team": "speech", "gpus": 8, "estimated_minutes": 30,
        "submitted_at": now.isoformat(),
    }).json()["id"]
    monkeypatch.setattr(cloud_services, "_start_capacity_burst", lambda: True)
    monkeypatch.setattr(cloud_services.random, "uniform", lambda lower, upper: 300 if lower == 60 else 4)
    engine.broker_tick(now + timedelta(minutes=5))
    monkeypatch.setattr(cloud_services, "_start_capacity_burst", lambda: False)
    engine.broker_tick(now + timedelta(minutes=6))
    with session_factory() as session:
        assert session.get(Job, first).status == "succeeded"
        assert session.get(Job, second).status == "queued"
        assert session.get(ProviderState, 1).capacity_unavailable_until is not None
        assert session.query(Node).count() == 1
    engine.broker_tick(now + timedelta(minutes=9))
    with session_factory() as session:
        assert session.query(Node).count() == 1
    engine.broker_tick(now + timedelta(minutes=10))
    engine.broker_tick(now + timedelta(minutes=14))
    with session_factory() as session:
        assert session.get(Job, second).status == "running"


def test_node_launch_reports_capacity_outage(broker, monkeypatch):
    client, _, now = broker
    monkeypatch.setattr(cloud_services, "_start_capacity_burst", lambda: True)
    monkeypatch.setattr(cloud_services.random, "uniform", lambda lower, upper: 60)
    response = client.post("/api/nodes", json={"node_type": "gpu-s"})
    assert response.status_code == 503
    assert response.headers["retry-after"] == "60"
    monkeypatch.setattr(cloud_services, "_start_capacity_burst", lambda: False)
    assert client.post("/api/nodes", json={"node_type": "gpu-s"}).status_code == 503
    monkeypatch.setattr(cloud_services, "utcnow", lambda: now + timedelta(seconds=60))
    assert client.post("/api/nodes", json={"node_type": "gpu-s"}).status_code == 201


def test_scheduler_tick_starts_job_when_node_becomes_ready(broker, monkeypatch):
    from scheduler import engine
    from scheduler.worker import broker_tick

    client, session_factory, now = broker
    monkeypatch.setattr(engine, "SessionLocal", session_factory)
    node_id = client.post("/api/nodes", json={"node_type": "gpu-m"}).json()["id"]
    job_id = client.post("/api/jobs", json={
        "team": "vision", "gpus": 2, "estimated_minutes": 30,
        "submitted_at": now.isoformat(),
    }).json()["id"]
    broker_tick(now + timedelta(minutes=4))
    with session_factory() as session:
        node = session.get(Node, node_id)
        job = session.get(Job, job_id)
        assert node.status == "ready"
        assert node.used_gpus == 2
        assert node.assigned_team == "vision"
        assert job.status == "running"
        assert job.node_id == node_id


def test_scheduler_shares_capacity_only_with_same_team(broker, monkeypatch):
    from scheduler import engine

    client, session_factory, now = broker
    monkeypatch.setattr(engine, "SessionLocal", session_factory)
    node_id = client.post("/api/nodes", json={"node_type": "gpu-m"}).json()["id"]
    job_ids = []
    for index, team in enumerate(("vision", "vision", "speech")):
        response = client.post("/api/jobs", json={
            "team": team, "gpus": 2, "estimated_minutes": 30,
            "submitted_at": (now + timedelta(seconds=index)).isoformat(),
        })
        job_ids.append(response.json()["id"])
    engine.broker_tick(now + timedelta(minutes=4))
    with session_factory() as session:
        assert session.get(Node, node_id).used_gpus == 4
        assert [session.get(Job, job_id).status for job_id in job_ids] == [
            "running", "running", "queued",
        ]


def test_scheduler_preserves_launch_failure_and_billing(broker, monkeypatch):
    from scheduler import engine

    client, session_factory, now = broker
    monkeypatch.setattr(engine, "SessionLocal", session_factory)
    monkeypatch.setattr(cloud_services.random, "random", lambda: 0.01)
    node_id = client.post("/api/nodes", json={"node_type": "gpu-s"}).json()["id"]
    engine.broker_tick(now + timedelta(minutes=5))
    with session_factory() as session:
        assert session.get(Node, node_id).status == "launching"
    engine.broker_tick(now + timedelta(minutes=15))
    with session_factory() as session:
        node = session.get(Node, node_id)
        assert node.status == "failed"
        assert node.total_cost == pytest.approx(0.25)


def test_scheduler_completes_jobs_and_reaps_idle_nodes(broker, monkeypatch):
    from scheduler import engine

    client, session_factory, now = broker
    monkeypatch.setattr(engine, "SessionLocal", session_factory)
    node_id = client.post("/api/nodes", json={"node_type": "gpu-m"}).json()["id"]
    job_id = client.post("/api/jobs", json={
        "team": "vision", "gpus": 2, "estimated_minutes": 1,
        "submitted_at": now.isoformat(),
    }).json()["id"]
    engine.broker_tick(now + timedelta(minutes=4))
    engine.broker_tick(now + timedelta(minutes=5))
    with session_factory() as session:
        assert session.get(Job, job_id).status == "succeeded"
        assert session.get(Node, node_id).used_gpus == 0
    engine.broker_tick(now + timedelta(minutes=15, seconds=1))
    with session_factory() as session:
        node = session.get(Node, node_id)
        assert node.status == "terminated"
        assert node.total_cost == pytest.approx(4.5 * 901 / 3600)


def test_scheduler_lifespan_runs_background_tick(broker, monkeypatch):
    from scheduler import engine, worker

    client, session_factory, now = broker
    monkeypatch.setattr(engine, "SessionLocal", session_factory)
    node_id = client.post("/api/nodes", json={"node_type": "gpu-s"}).json()["id"]
    monkeypatch.setattr(worker, "broker_tick", lambda: engine.broker_tick(now + timedelta(minutes=4)))

    async def exercise_lifespan():
        ticked = asyncio.Event()

        async def run_tick(function):
            function()
            ticked.set()

        monkeypatch.setattr(worker.asyncio, "to_thread", run_tick)
        async with worker.scheduler_lifespan(FastAPI()):
            await asyncio.wait_for(ticked.wait(), timeout=1)

    asyncio.run(exercise_lifespan())
    with session_factory() as session:
        assert session.get(Node, node_id).status == "ready"


@pytest.mark.parametrize("gpus", [1, 2, 4, 8])
def test_valid_gpu_requests(broker, gpus):
    client, _, _ = broker
    response = client.post("/api/jobs", json={"team": "speech", "gpus": gpus, "estimated_minutes": 1})
    assert response.status_code == 201


@pytest.mark.parametrize("payload", [
    {"team": "speech", "gpus": 3, "estimated_minutes": 1},
    {"team": "speech", "gpus": 16, "estimated_minutes": 1},
    {"team": "speech", "gpus": 1, "estimated_minutes": 0},
    {"team": "speech", "gpus": 1, "estimated_minutes": 1, "priority": "urgent"},
])
def test_invalid_job_submissions(broker, payload):
    client, _, _ = broker
    assert client.post("/api/jobs", json=payload).status_code == 422


def test_queue_order_filters_pagination_and_delete(broker):
    client, _, _ = broker
    jobs = []
    for team, priority in [("vision", "low"), ("speech", "normal"), ("vision", "high")]:
        response = client.post("/api/jobs", json={
            "team": team, "gpus": 1, "estimated_minutes": 5, "priority": priority,
        })
        jobs.append(response.json())
    assert [job["priority"] for job in client.get("/api/jobs/queue").json()] == ["high", "normal", "low"]
    assert len(client.get("/api/jobs/queue", params={"team": "vision", "limit": 1}).json()) == 1
    assert len(client.get("/api/jobs", params={"team": "vision", "status": "queued", "priority": "high"}).json()) == 1
    assert client.delete(f"/api/jobs/{jobs[0]['id']}").status_code == 400
    assert client.post(f"/api/jobs/{jobs[0]['id']}/cancel").status_code == 200
    assert client.delete(f"/api/jobs/{jobs[0]['id']}").status_code == 200
    assert client.get(f"/api/jobs/{jobs[0]['id']}").status_code == 404
    assert client.post("/api/jobs/missing/cancel").status_code == 404


@pytest.mark.parametrize("node_type,gpus,price", [
    ("gpu-s", 1, 1.0), ("gpu-m", 4, 4.5), ("gpu-l", 8, 8.5),
])
def test_node_specifications_and_interruptible_price(broker, node_type, gpus, price):
    client, _, _ = broker
    node = client.post("/api/nodes", json={"node_type": node_type, "is_interruptible": True}).json()
    assert node["total_gpus"] == gpus
    assert node["price_per_hour"] == pytest.approx(price * 0.35)
    assert node["is_interruptible"] is True


def test_node_limit_and_termination_history(broker):
    client, _, _ = broker
    nodes = [client.post("/api/nodes", json={"node_type": "gpu-s"}).json() for _ in range(10)]
    assert client.post("/api/nodes", json={"node_type": "gpu-s"}).status_code == 409
    assert len(client.get("/api/nodes").json()) == 10
    node_id = nodes[0]["id"]
    first = client.delete(f"/api/nodes/{node_id}")
    second = client.delete(f"/api/nodes/{node_id}")
    assert first.json() == second.json()
    assert client.post("/api/nodes", json={"node_type": "gpu-s"}).status_code == 201
    assert client.get(f"/api/nodes/{node_id}").json()["status"] == "terminated"
    assert client.get("/api/nodes/missing").status_code == 404
    assert client.delete("/api/nodes/missing").status_code == 404
    assert client.post("/api/nodes", json={"node_type": "unknown"}).status_code == 422


def test_failed_launch_after_fifteen_minutes(broker, monkeypatch):
    client, _, now = broker
    monkeypatch.setattr(cloud_services.random, "random", lambda: 0.01)
    node = client.post("/api/nodes", json={"node_type": "gpu-s"}).json()
    monkeypatch.setattr(cloud_services, "utcnow", lambda: now + timedelta(minutes=14))
    assert client.get(f"/api/nodes/{node['id']}").json()["status"] == "launching"
    monkeypatch.setattr(cloud_services, "utcnow", lambda: now + timedelta(minutes=15))
    failed = client.get(f"/api/nodes/{node['id']}").json()
    assert failed["status"] == "failed"
    assert failed["total_cost"] == pytest.approx(0.25)
    assert client.delete(f"/api/nodes/{node['id']}").json()["status"] == "failed"


def test_termination_rejects_assigned_active_jobs(broker):
    client, session_factory, _ = broker
    node = client.post("/api/nodes", json={"node_type": "gpu-m"}).json()
    job = client.post("/api/jobs", json={"team": "vision", "gpus": 1, "estimated_minutes": 5}).json()
    with session_factory() as session:
        session.get(Job, job["id"]).node_id = node["id"]
        session.commit()
    assert client.delete(f"/api/nodes/{node['id']}").status_code == 409
    assert client.get(f"/api/nodes/{node['id']}").json()["status"] == "launching"


def test_new_session_preserves_launch_decision(broker, monkeypatch):
    client, session_factory, now = broker
    node = client.post("/api/nodes", json={"node_type": "gpu-s"}).json()
    with session_factory() as session:
        stored = session.get(Node, node["id"])
        assert stored.launch_transition_at is not None
        assert stored.launch_will_fail is False
    monkeypatch.setattr(cloud_services, "utcnow", lambda: now + timedelta(minutes=4))
    assert client.get(f"/api/nodes/{node['id']}").json()["status"] == "ready"


def test_cancel_running_job_releases_gpus(broker):
    client, session_factory, _ = broker
    node = client.post("/api/nodes", json={"node_type": "gpu-m"}).json()
    job = client.post("/api/jobs", json={"team": "vision", "gpus": 2, "estimated_minutes": 5}).json()
    with session_factory() as session:
        stored_node = session.get(Node, node["id"])
        stored_node.used_gpus = 2
        stored_job = session.get(Job, job["id"])
        stored_job.node_id = node["id"]
        stored_job.status = "running"
        stored_job.started_at = datetime.now(timezone.utc) - timedelta(minutes=30)
        session.commit()
    response = client.post(f"/api/jobs/{job['id']}/cancel")
    assert response.status_code == 200
    assert response.json()["gpu_hours"] == pytest.approx(1.0, abs=0.01)
    assert client.get(f"/api/nodes/{node['id']}").json()["free_gpus"] == 4


def test_cancel_running_job_with_timezone_aware_timestamps(broker):
    client, session_factory, now = broker
    node_id = client.post("/api/nodes", json={"node_type": "gpu-m"}).json()["id"]
    job_id = client.post("/api/jobs", json={"team": "vision", "gpus": 2, "estimated_minutes": 5}).json()["id"]
    with session_factory() as session:
        node = session.get(Node, node_id)
        node.used_gpus = 2
        job = session.get(Job, job_id)
        job.node_id = node_id
        job.node = node
        job.status = "running"
        job.started_at = now - timedelta(minutes=30)
        cancelled = jobs_db.cancel_job(session, job, current_time=now)
        assert cancelled.status == "cancelled"
        assert cancelled.gpu_hours == pytest.approx(1.0)
        assert node.used_gpus == 0
        assert node.last_idle_at is not None


def test_launch_state_survives_database_reopen(tmp_path, monkeypatch):
    path = tmp_path / "broker.sqlite"
    url = f"sqlite:///{path}"
    engine = create_engine(url)
    Base.metadata.create_all(engine)
    now = datetime(2025, 3, 3, tzinfo=timezone.utc)
    monkeypatch.setattr(cloud_services, "utcnow", lambda: now)
    monkeypatch.setattr(cloud_services.random, "random", lambda: 0.5)
    monkeypatch.setattr(cloud_services.random, "uniform", lambda lower, upper: 4.0)
    from cloud.schema import NodeCreate

    with sessionmaker(bind=engine)() as session:
        node_id = cloud_services.launch_node(session, NodeCreate(node_type="gpu-s")).id
    engine.dispose()
    reopened = create_engine(url)
    monkeypatch.setattr(cloud_services, "utcnow", lambda: now + timedelta(minutes=4))
    with sessionmaker(bind=reopened)() as session:
        node = cloud_services.get_node(session, node_id)
        assert node.status == "ready"
        assert node.ready_at is not None
    reopened.dispose()


def test_main_application_mappers_configure():
    result = subprocess.run(
        [sys.executable, "-c", "from main import app; from sqlalchemy.orm import configure_mappers; configure_mappers()"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.xfail(strict=True, reason="GPU-hours currently prefer replay actual_minutes over elapsed run time")
def test_gpu_hours_use_elapsed_runtime_not_trace_actual():
    start = datetime(2025, 3, 3, tzinfo=timezone.utc)
    job = Job(gpus=2, actual_minutes=60, started_at=start, finished_at=start + timedelta(minutes=30))
    assert job.calculate_gpu_hours() == pytest.approx(1.0)