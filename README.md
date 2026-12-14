# Job Broker Backend 🚀

## GPU Job Scheduling and Cost Management System

A FastAPI-based backend for managing GPU job submissions, scheduling, resource allocation, and cost tracking across teams. Implements fair queue management, automatic node provisioning/termination, and comprehensive cost reporting.

**Status:** Requirements 1 & 6 Complete ✅
- [x] Requirement 1: Submit a Job (with idempotency)
- [x] Requirement 6: Cost Report API (with fair cost attribution)

[![FastAPI](https://img.shields.io/badge/FastAPI-0.100%25-009688?style=flat&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Python](https://img.shields.io/badge/Python-3.9%2B-blue?style=flat&logo=python&logoColor=white)](https://www.python.org/)
[![SQLAlchemy](https://img.shields.io/badge/SQLAlchemy-ORM-red?style=flat&logo=sqlalchemy&logoColor=white)](https://www.sqlalchemy.org/)
[![JWT Auth](https://img.shields.io/badge/JWT-Authentication-green?style=flat)](https://jwt.io/)

---

## 📋 Core Features

### 1. Job Management
- **Submit jobs** with team, GPU requirements, duration, and priority
- **Idempotency keys** prevent duplicate job submissions
- **Priority levels**: low, normal, high
- **Job lifecycle**: queued → running → succeeded/failed/cancelled

### 2. Scheduling & Placement
- Automatic node provisioning based on job requirements
- Fairness between teams (priority + aging)
- Reuses finished job capacity within teams
- 10-node concurrent limit

### 3. Cost Tracking
- Per-job GPU-hour billing
- Idle node cost attribution to assigned teams
- Real-time cost reporting with percentile wait times
- Cluster-wide cost aggregation

### 4. Security
- JWT Bearer token authentication
- Role-based access control
- User registration and login
- 300-minute token expiry

---

## 🏗️ Project Architecture

```text
job_broker_backend/
├── auth/                    # JWT Authentication
│   ├── jwt.py              # Token generation & verification
│   ├── router.py           # Register, login, user endpoints
│   └── schema.py           # TokenData, UserCreate schemas
├── jobs/                    # Job Management
│   ├── models.py           # Job ORM model
│   ├── router.py           # Job endpoints (submit, list, cancel, etc.)
│   ├── services.py         # Job business logic
│   ├── db.py               # Database operations
│   └── schema.py           # JobCreate, JobResponse schemas
├── cloud/                   # Node Management
│   ├── models.py           # Node ORM model
│   ├── router.py           # Node endpoints (launch, list, terminate)
│   ├── services.py         # Node provisioning logic
│   └── schema.py           # NodeCreate, NodeResponse schemas
├── scheduler/              # Background Scheduler
│   ├── engine.py           # Scheduling algorithm & broker tick
│   └── worker.py           # Background task runner
├── config/
│   └── db.py               # SQLAlchemy setup & session factory
├── data/
│   └── 01a_trace.csv       # Synthetic job submission trace
├── tests/
│   └── test_broker.py      # Comprehensive test suite
├── main.py                 # FastAPI application entrypoint
└── README.md              # This file
```

---

## 🚀 Quick Start

### Setup

```bash
# Create virtual environment
python -m venv venv
source venv/bin/activate  # On Windows: venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt

# Run migrations (if applicable)
alembic upgrade head  # or manual setup

# Start server
uvicorn main:app --reload
```

### API Endpoints

#### Authentication (Public)
```
POST   /api/auth/register        Register new user
POST   /api/auth/login           Login & get JWT token
GET    /api/auth/users           List all users
```

#### Jobs (Requires Authentication)
```
POST   /api/jobs                 Submit a job
GET    /api/jobs                 List all jobs (with filters)
GET    /api/jobs/queue           Get queued jobs
GET    /api/jobs/cost-report     Cost report for time window
GET    /api/jobs/{job_id}        Get job details
POST   /api/jobs/{job_id}/cancel Cancel a job
DELETE /api/jobs/{job_id}        Delete a job
```

#### Nodes (Requires Authentication)
```
POST   /api/nodes                Launch a node
GET    /api/nodes                List all nodes
GET    /api/nodes/{node_id}      Get node details
DELETE /api/nodes/{node_id}      Terminate a node
```

---

## 📚 Usage Examples

### 1. Register & Login

```bash
# Register
curl -X POST http://localhost:8000/api/auth/register \
  -H "Content-Type: application/json" \
  -d '{
    "username": "alice",
    "email": "alice@company.com",
    "password": "securepass123"
  }'

# Login
curl -X POST http://localhost:8000/api/auth/login \
  -H "Content-Type: application/json" \
  -d '{
    "email": "alice@company.com",
    "password": "securepass123"
  }'

# Save token
TOKEN="eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9..."
```

### 2. Submit a Job

```bash
curl -X POST http://localhost:8000/api/jobs \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "team": "vision",
    "gpus": 2,
    "estimated_minutes": 60.0,
    "priority": "high",
    "idempotency_key": "experiment-run-1"
  }'

# Response (201 Created)
{
  "id": "550e8400-e29b-41d4-a716-446655440000",
  "team": "vision",
  "gpus": 2,
  "estimated_minutes": 60.0,
  "priority": "high",
  "status": "queued",
  "submitted_at": "2026-12-14T10:13:08.877000+05:30"
}
```

### 3. Get Cost Report

```bash
curl -X GET "http://localhost:8000/api/jobs/cost-report?start_time=2026-12-13T00:00:00Z&end_time=2026-12-14T00:00:00Z" \
  -H "Authorization: Bearer $TOKEN"

# Response
{
  "start_time": "2026-12-13T00:00:00+00:00",
  "end_time": "2026-12-14T00:00:00+00:00",
  "total_cluster_cost": 1234.56,
  "total_idle_cost": 234.56,
  "teams": [
    {
      "team": "vision",
      "gpu_hours": 128.0,
      "direct_job_cost": 512.00,
      "idle_allocated_cost": 128.00,
      "total_cost": 640.00,
      "total_jobs": 32,
      "succeeded_jobs": 30,
      "failed_jobs": 2,
      "cancelled_jobs": 0,
      "p50_wait_time_seconds": 45.0,
      "p95_wait_time_seconds": 180.0,
      "p99_wait_time_seconds": 300.0
    }
  ]
}
```

---

## 🧪 Testing

```bash
# Run all tests
pytest tests/ -v

# Run specific test
pytest tests/test_broker.py::test_submit_duplicate_get_and_cancel_job -v

# Run with coverage
pytest tests/ --cov=jobs,cloud,auth,scheduler --cov-report=html
```

**Current Status:** 29+ tests passing, covering:
- ✅ Job submission with idempotency
- ✅ Scheduler placement and fairness
- ✅ Cost reporting and attribution
- ✅ Node provisioning and reaping
- ✅ Job cancellation and deletion

---

## 📝 Implementation Details

### Requirement 1: Submit a Job ✅

Submit jobs with team, GPU count (1/2/4/8), duration, and priority.

**Key Feature:** Idempotency - Same `idempotency_key` returns existing job, never creates duplicates.

```python
# First submission → 201 Created
response = requests.post("/api/jobs", json={
    "team": "vision",
    "gpus": 2,
    "estimated_minutes": 60.0,
    "idempotency_key": "run-1"
})
job_id = response.json()["id"]

# Duplicate with same key → 200 OK (same job)
response = requests.post("/api/jobs", json={...})  # Same data
assert response.json()["id"] == job_id  # True!
```

### Requirement 6: Cost Report API ✅

Generate cost reports for time windows with:
- Per-team GPU-hours and costs
- Idle node cost attribution
- Wait-time percentiles (p50, p95, p99)
- Job outcome counts

**Cost Attribution Policy:**
- Direct job cost: `node.price_per_hour × gpu_hours`
- Idle node cost: Attributed to assigned team when available
- Rationale: Teams own nodes after first placement; incentivizes right-sizing

---

## 🔐 Authentication & Security

All job and node management endpoints require JWT Bearer token authentication.

**Public endpoints:**
- POST `/api/auth/register`
- POST `/api/auth/login`
- GET `/api/auth/users`
- GET `/api/health`
- GET `/docs` (Swagger UI)

**Token Configuration** (edit `auth/jwt.py`):
```python
SECRET_KEY = "your-secret-key"           # Change for production!
ACCESS_TOKEN_EXPIRE_MINUTES = 300        # 5 hours
ALGORITHM = "HS256"
```

---

## 📊 Database Schema

### Jobs Table
- `id` (UUID, PK)
- `idempotency_key` (STRING, UNIQUE, nullable) - Prevents duplicates
- `team` (STRING, indexed)
- `gpus` (INTEGER) - 1, 2, 4, or 8
- `estimated_minutes` (FLOAT)
- `priority` (STRING) - low, normal, high
- `status` (STRING) - queued, running, succeeded, failed, cancelled
- `submitted_at` (DATETIME, indexed)
- `started_at` (DATETIME, nullable)
- `finished_at` (DATETIME, nullable)
- `gpu_hours` (FLOAT) - Computed on completion
- `cost` (FLOAT) - Computed based on actual usage

### Nodes Table
- `id` (UUID, PK)
- `node_type` (STRING) - gpu-s, gpu-m, gpu-l
- `total_gpus` (INTEGER)
- `used_gpus` (INTEGER)
- `price_per_hour` (FLOAT)
- `status` (STRING) - launching, ready, failed, terminated
- `assigned_team` (STRING, nullable)
- `launched_at` (DATETIME)
- `ready_at` (DATETIME, nullable)
- `terminated_at` (DATETIME, nullable)
- `total_cost` (FLOAT)

---

## 🎯 Remaining Requirements

- **Requirement 2:** Scheduling (In Progress)
- **Requirement 3:** Idle Reaper (Implemented)
- **Requirement 4:** Job Lifecycle (Implemented)
- **Requirement 5:** Fairness Policy (Implemented - priority + aging)
- **Requirement 7:** Restart Safety (Needs testing)
- **Requirement 8:** Trace Replay (TODO)

---

## 🛠️ Development

### Environment Variables

```bash
# Database
DATABASE_URL=sqlite:///./test.db

# Scheduler
IDLE_REAPER_MINUTES=10            # Node idle timeout
SCHEDULER_TICK_SECONDS=5          # Scheduling frequency

# Cloud Provider
MAX_NODES=10                       # Concurrent node limit
CAPACITY_BURST_NODES=10           # Emergency capacity

# Auth
SECRET_KEY=your-secret-key-here
ACCESS_TOKEN_EXPIRE_MINUTES=300
```

### Code Style

- Python 3.9+ compatible
- Type annotations for all functions
- Pydantic for validation
- SQLAlchemy ORM for database
- FastAPI for routing

---

## 📄 License

ISC License - See LICENSE file

---

## 👥 Contributors

- Amit (Apfirebolt) - Main implementation
- Copilot - AI assistance

**Last Updated:** 2026-12-14
