from datetime import datetime
from typing import Annotated, Literal, Optional
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints

from .models import JobPriority, JobStatus


class JobBase(BaseModel):
    team: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    gpus: int = Field(..., ge=1, le=8, description="Number of GPUs needed (1, 2, 4, 8)")
    estimated_minutes: float = Field(..., gt=0, allow_inf_nan=False, description="Estimated job duration in minutes")
    priority: JobPriority = Field(default=JobPriority.NORMAL, description="Priority: low, normal, high")
    idempotency_key: Optional[str] = Field(
        default=None,
        min_length=1,
        max_length=255,
        description="Client-supplied key to guarantee duplicate submissions do not create duplicate jobs"
    )


class JobCreate(JobBase):
    # Optional fields for trace replay and simulation
    actual_minutes: Optional[float] = Field(default=None, ge=0, allow_inf_nan=False, description="Actual runtime in minutes (for replay/simulation)")
    outcome: Optional[Literal["succeeded", "failed", "cancelled"]] = Field(default=None, description="Target outcome for simulation")
    submitted_at: Optional[AwareDatetime] = Field(default=None, description="Submission timestamp (defaults to now)")


class JobResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    idempotency_key: Optional[str] = None
    team: str
    gpus: int
    estimated_minutes: float
    actual_minutes: Optional[float] = None
    priority: JobPriority
    status: JobStatus
    outcome: Optional[str] = None
    node_id: Optional[str] = None
    submitted_at: datetime
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    error_message: Optional[str] = None
    gpu_hours: float
    cost: float
    wait_time_seconds: Optional[float] = None
    execution_time_seconds: Optional[float] = None


class JobSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    team: str
    gpus: int
    priority: JobPriority
    status: JobStatus
    submitted_at: datetime
    started_at: Optional[datetime] = None
    node_id: Optional[str] = None


class NodeResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    node_type: str
    total_gpus: int
    used_gpus: int
    free_gpus: int
    price_per_hour: float
    is_interruptible: bool
    status: str
    assigned_team: Optional[str] = None
    launched_at: datetime
    ready_at: Optional[datetime] = None
    terminated_at: Optional[datetime] = None
    last_idle_at: Optional[datetime] = None
    total_cost: float


class CostReportItem(BaseModel):
    team: str
    gpu_hours: float
    direct_job_cost: float
    idle_allocated_cost: float
    total_cost: float
    total_jobs: int
    succeeded_jobs: int
    failed_jobs: int
    cancelled_jobs: int
    p50_wait_time_seconds: Optional[float] = None
    p95_wait_time_seconds: Optional[float] = None
    p99_wait_time_seconds: Optional[float] = None


class CostReportResponse(BaseModel):
    start_time: datetime
    end_time: datetime
    total_cluster_cost: float
    total_idle_cost: float
    teams: list[CostReportItem]
