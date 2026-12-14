"""
Test suite for Trace Replay feature

Tests uploading a trace CSV file and replaying jobs through the system.
"""

import io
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

SAMPLE_TRACE_CSV = """submitted_at,team,gpus,estimated_minutes,actual_minutes,priority,outcome
2026-12-01T08:00:00Z,vision,4,60,55,high,succeeded
2026-12-01T08:05:00Z,nlp,2,30,32,normal,succeeded
2026-12-01T08:10:00Z,forecast,1,15,,low,succeeded
2026-12-01T08:15:00Z,speech,8,120,110,high,failed
2026-12-01T08:20:00Z,platform,2,45,45,normal,succeeded
"""


def make_csv_upload(content: str = SAMPLE_TRACE_CSV, filename: str = "trace.csv"):
    """Helper to build a TestClient multipart file tuple."""
    return {"file": (filename, io.BytesIO(content.encode("utf-8")), "text/csv")}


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
    """Test suite for CSV file upload trace replay functionality"""

    def test_replay_trace_endpoint_exists(self, test_app):
        """Test that trace replay endpoint accepts a CSV file upload."""
        client, _ = test_app
        response = client.post("/api/jobs/replay/trace", files=make_csv_upload())
        assert response.status_code == 200

    def test_replay_trace_returns_valid_response(self, test_app):
        """Test that trace replay returns expected response structure."""
        client, _ = test_app
        response = client.post("/api/jobs/replay/trace", files=make_csv_upload())

        assert response.status_code == 200
        result = response.json()

        assert "jobs_submitted" in result
        assert "jobs_failed" in result
        assert "unique_teams" in result
        assert "teams" in result

        assert isinstance(result["jobs_submitted"], int)
        assert isinstance(result["jobs_failed"], int)
        assert isinstance(result["unique_teams"], int)
        assert isinstance(result["teams"], list)

        assert result["jobs_submitted"] == 5
        assert result["jobs_failed"] == 0
        assert result["unique_teams"] == 5

    def test_replay_trace_creates_jobs_in_database(self, test_app):
        """Test that replay trace creates jobs in the database."""
        client, session_factory = test_app

        response = client.post("/api/jobs/replay/trace", files=make_csv_upload())
        assert response.status_code == 200

        result = response.json()
        jobs_submitted = result["jobs_submitted"]

        with session_factory() as session:
            job_count = session.query(Job).count()
            assert job_count == jobs_submitted
            assert job_count == 5

    def test_replay_trace_has_correct_teams(self, test_app):
        """Test that replayed jobs have correct team names."""
        client, session_factory = test_app

        response = client.post("/api/jobs/replay/trace", files=make_csv_upload())
        assert response.status_code == 200

        result = response.json()
        teams_in_response = set(result["teams"])

        with session_factory() as session:
            teams_in_db = {
                team[0] for team in session.query(Job.team).distinct().all()
            }
            assert teams_in_response == teams_in_db
            assert teams_in_response == {"vision", "nlp", "forecast", "speech", "platform"}

    def test_replay_trace_has_idempotency_keys(self, test_app):
        """Test that replayed jobs have trace-prefixed idempotency keys."""
        client, session_factory = test_app

        response = client.post("/api/jobs/replay/trace", files=make_csv_upload())
        assert response.status_code == 200

        with session_factory() as session:
            jobs = session.query(Job).all()
            assert len(jobs) > 0
            for job in jobs:
                assert job.idempotency_key is not None
                assert job.idempotency_key.startswith("trace-")

    def test_replay_trace_multiple_calls_idempotent(self, test_app):
        """Test that uploading the same trace file twice does not create duplicate jobs."""
        client, session_factory = test_app

        response1 = client.post("/api/jobs/replay/trace", files=make_csv_upload())
        assert response1.status_code == 200
        assert response1.json()["jobs_submitted"] == 5

        with session_factory() as session:
            count_after_first = session.query(Job).count()

        response2 = client.post("/api/jobs/replay/trace", files=make_csv_upload())
        assert response2.status_code == 200
        assert response2.json()["jobs_submitted"] == 0

        with session_factory() as session:
            count_after_second = session.query(Job).count()
            assert count_after_first == count_after_second == 5

    def test_replay_trace_preserves_actual_minutes(self, test_app):
        """Test that actual_minutes from trace are preserved when provided."""
        client, session_factory = test_app

        response = client.post("/api/jobs/replay/trace", files=make_csv_upload())
        assert response.status_code == 200

        with session_factory() as session:
            jobs = session.query(Job).all()
            jobs_with_actual = [j for j in jobs if j.actual_minutes is not None]
            assert len(jobs_with_actual) == 4

    def test_replay_trace_maintains_submission_order(self, test_app):
        """Test that jobs maintain submission order from trace."""
        client, session_factory = test_app

        response = client.post("/api/jobs/replay/trace", files=make_csv_upload())
        assert response.status_code == 200

        with session_factory() as session:
            jobs = session.query(Job).order_by(Job.submitted_at).all()
            for i in range(len(jobs) - 1):
                assert jobs[i].submitted_at <= jobs[i + 1].submitted_at

    def test_replay_trace_outcome_preserved(self, test_app):
        """Test that outcome field is preserved during replay."""
        client, session_factory = test_app

        response = client.post("/api/jobs/replay/trace", files=make_csv_upload())
        assert response.status_code == 200

        with session_factory() as session:
            jobs = session.query(Job).all()
            outcomes = {j.outcome for j in jobs if j.outcome is not None}
            assert "succeeded" in outcomes
            assert "failed" in outcomes

    def test_replay_trace_teams_sorted(self, test_app):
        """Test that returned teams are sorted alphabetically."""
        client, _ = test_app

        response = client.post("/api/jobs/replay/trace", files=make_csv_upload())
        assert response.status_code == 200

        teams = response.json()["teams"]
        assert teams == sorted(teams)

    def test_replay_trace_gpu_and_priority_validation(self, test_app):
        """Test that valid rows succeed and invalid GPU/duration rows are counted in jobs_failed."""
        client, session_factory = test_app

        mixed_csv = """submitted_at,team,gpus,estimated_minutes,actual_minutes,priority,outcome
2026-12-01T08:00:00Z,vision,4,60,55,high,succeeded
2026-12-01T08:05:00Z,nlp,3,30,30,normal,succeeded
2026-12-01T08:10:00Z,forecast,2,0,10,low,succeeded
"""
        response = client.post("/api/jobs/replay/trace", files=make_csv_upload(mixed_csv))
        assert response.status_code == 200

        result = response.json()
        assert result["jobs_submitted"] == 1
        assert result["jobs_failed"] == 2

        with session_factory() as session:
            jobs = session.query(Job).all()
            assert len(jobs) == 1
            assert jobs[0].gpus in {1, 2, 4, 8}
            assert jobs[0].priority in {"low", "normal", "high"}

    def test_replay_trace_rejects_non_csv_file(self, test_app):
        """Test that uploading a non-.csv file returns 400."""
        client, _ = test_app
        response = client.post(
            "/api/jobs/replay/trace",
            files=make_csv_upload(SAMPLE_TRACE_CSV, filename="trace.txt"),
        )
        assert response.status_code == 400

    def test_replay_trace_rejects_empty_file(self, test_app):
        """Test that uploading an empty file returns 400."""
        client, _ = test_app
        response = client.post(
            "/api/jobs/replay/trace",
            files=make_csv_upload("", filename="empty.csv"),
        )
        assert response.status_code == 400

    def test_replay_trace_rejects_missing_headers(self, test_app):
        """Test that a CSV missing required columns returns 422."""
        client, _ = test_app
        bad_header_csv = "submitted_at,team,gpus\n2026-12-01T08:00:00Z,vision,4\n"
        response = client.post(
            "/api/jobs/replay/trace",
            files=make_csv_upload(bad_header_csv, filename="bad.csv"),
        )
        assert response.status_code == 422