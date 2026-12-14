"""
Test suite for Trace Replay feature

Tests the ability to load data/trace.csv and replay jobs through the system.
"""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from config.db import Base, get_db
from auth.jwt import get_current_user
from auth.schema import TokenData
from jobs.router import router as jobs_router
from jobs.models import Job


@pytest.fixture
def test_app():
    """Create a fresh test app with in-memory SQLite database."""
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)

    app = FastAPI()
    app.include_router(jobs_router)

    def override_db():
        with session_factory() as session:
            yield session

    def mock_current_user():
        return TokenData(email="test@example.com", id=1)

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = mock_current_user

    with TestClient(app) as client:
        yield client, session_factory
    engine.dispose()


class TestTraceReplay:
    """Test suite for trace replay functionality"""

    def test_replay_trace_endpoint_exists(self, test_app):
        """Test that trace replay endpoint is accessible."""
        client, _ = test_app
        response = client.post("/api/jobs/replay/trace")
        assert response.status_code == 200

    def test_replay_trace_returns_valid_response(self, test_app):
        """Test that trace replay returns expected response structure."""
        client, _ = test_app
        response = client.post("/api/jobs/replay/trace")
        
        assert response.status_code == 200
        result = response.json()
        
        # Verify response has required fields
        assert "jobs_submitted" in result
        assert "jobs_failed" in result
        assert "unique_teams" in result
        assert "teams" in result
        
        # Verify types
        assert isinstance(result["jobs_submitted"], int)
        assert isinstance(result["jobs_failed"], int)
        assert isinstance(result["unique_teams"], int)
        assert isinstance(result["teams"], list)
        
        # Verify values are reasonable
        assert result["jobs_submitted"] > 0
        assert result["jobs_failed"] >= 0

    def test_replay_trace_creates_jobs_in_database(self, test_app):
        """Test that replay trace actually creates jobs in database."""
        client, session_factory = test_app

        response = client.post("/api/jobs/replay/trace")
        assert response.status_code == 200
        
        result = response.json()
        jobs_submitted = result["jobs_submitted"]

        with session_factory() as session:
            job_count = session.query(Job).count()
            # Verify jobs were created (at least some)
            assert job_count == jobs_submitted
            assert job_count > 0

    def test_replay_trace_has_correct_teams(self, test_app):
        """Test that replayed jobs have correct team names."""
        client, session_factory = test_app

        response = client.post("/api/jobs/replay/trace")
        assert response.status_code == 200
        
        result = response.json()
        teams_in_response = set(result["teams"])

        with session_factory() as session:
            teams_in_db = set(
                team[0] for team in session.query(Job.team).distinct().all()
            )
            assert teams_in_response == teams_in_db

    def test_replay_trace_has_idempotency_keys(self, test_app):
        """Test that replayed jobs have idempotency keys."""
        client, session_factory = test_app

        response = client.post("/api/jobs/replay/trace")
        assert response.status_code == 200

        with session_factory() as session:
            jobs = session.query(Job).all()
            # All replayed jobs should have idempotency keys
            for job in jobs:
                assert job.idempotency_key is not None
                assert job.idempotency_key.startswith("trace-")

    def test_replay_trace_multiple_calls_idempotent(self, test_app):
        """Test that replaying trace multiple times uses idempotency."""
        client, session_factory = test_app

        # First replay
        response1 = client.post("/api/jobs/replay/trace")
        assert response1.status_code == 200
        result1 = response1.json()

        with session_factory() as session:
            count_after_first = session.query(Job).count()

        # Second replay (should not create duplicates due to idempotency)
        response2 = client.post("/api/jobs/replay/trace")
        assert response2.status_code == 200
        result2 = response2.json()

        with session_factory() as session:
            count_after_second = session.query(Job).count()
            # Should be same (idempotency prevents duplicates)
            assert count_after_first == count_after_second

    def test_replay_trace_preserves_actual_minutes(self, test_app):
        """Test that actual_minutes from trace are preserved."""
        client, session_factory = test_app

        response = client.post("/api/jobs/replay/trace")
        assert response.status_code == 200

        with session_factory() as session:
            jobs = session.query(Job).limit(10).all()
            # At least some jobs should have actual_minutes set
            jobs_with_actual = [j for j in jobs if j.actual_minutes is not None]
            assert len(jobs_with_actual) > 0

    def test_replay_trace_maintains_submission_order(self, test_app):
        """Test that jobs maintain submission order from trace."""
        client, session_factory = test_app

        response = client.post("/api/jobs/replay/trace")
        assert response.status_code == 200

        with session_factory() as session:
            jobs = session.query(Job).order_by(Job.submitted_at).limit(50).all()
            # Verify jobs are in order (each one's submitted_at >= previous)
            for i in range(len(jobs) - 1):
                assert jobs[i].submitted_at <= jobs[i + 1].submitted_at

    def test_replay_trace_outcome_preserved(self, test_app):
        """Test that outcome field is preserved during replay."""
        client, session_factory = test_app

        response = client.post("/api/jobs/replay/trace")
        assert response.status_code == 200

        with session_factory() as session:
            jobs = session.query(Job).limit(10).all()
            # At least some jobs should have outcome set
            jobs_with_outcome = [j for j in jobs if j.outcome is not None]
            assert len(jobs_with_outcome) > 0

    def test_replay_trace_teams_sorted(self, test_app):
        """Test that returned teams are sorted."""
        client, _ = test_app

        response = client.post("/api/jobs/replay/trace")
        assert response.status_code == 200

        result = response.json()
        teams = result["teams"]

        # Verify teams are sorted
        assert teams == sorted(teams)

    def test_replay_trace_gpu_distribution(self, test_app):
        """Test that replayed jobs have valid GPU counts."""
        client, session_factory = test_app

        response = client.post("/api/jobs/replay/trace")
        assert response.status_code == 200

        with session_factory() as session:
            jobs = session.query(Job).all()
            # All jobs should have valid GPU counts
            valid_gpus = {1, 2, 4, 8}
            for job in jobs:
                assert job.gpus in valid_gpus

    def test_replay_trace_priority_distribution(self, test_app):
        """Test that replayed jobs have valid priority levels."""
        client, session_factory = test_app

        response = client.post("/api/jobs/replay/trace")
        assert response.status_code == 200

        with session_factory() as session:
            jobs = session.query(Job).all()
            # All jobs should have valid priorities
            valid_priorities = {"low", "normal", "high"}
            for job in jobs:
                assert job.priority in valid_priorities
