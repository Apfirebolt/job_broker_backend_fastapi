import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Optional

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import relationship

from config.db import Base
from cloud.models import Node


class JobPriority(str, Enum):
    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"


class JobStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class Job(Base):
    """
    Represents a compute job submitted to the Job Broker.
    """
    __tablename__ = "jobs"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    idempotency_key = Column(String(255), unique=True, nullable=True, index=True)
    team = Column(String(100), nullable=False, index=True)
    gpus = Column(Integer, nullable=False)
    estimated_minutes = Column(Float, nullable=False)
    actual_minutes = Column(Float, nullable=True)
    priority = Column(
        String(20),
        default=JobPriority.NORMAL.value,
        nullable=False,
        index=True,
    )
    status = Column(
        String(20),
        default=JobStatus.QUEUED.value,
        nullable=False,
        index=True,
    )
    outcome = Column(String(20), nullable=True)
    node_id = Column(
        String(36),
        ForeignKey("nodes.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    node = relationship("Node", back_populates="jobs")

    # Timestamps (all UTC with timezone)
    submitted_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
        index=True,
    )
    started_at = Column(DateTime(timezone=True), nullable=True)
    finished_at = Column(DateTime(timezone=True), nullable=True)
    error_message = Column(Text, nullable=True)

    # Accounting and billing metrics
    gpu_hours = Column(Float, default=0.0, nullable=False)
    cost = Column(Float, default=0.0, nullable=False)

    @property
    def wait_time_seconds(self) -> Optional[float]:
        """Time spent waiting in queue before starting."""
        if self.submitted_at and self.started_at:
            return (self.started_at - self.submitted_at).total_seconds()
        return None

    @property
    def execution_time_seconds(self) -> Optional[float]:
        """Time spent actively executing on a node."""
        if self.started_at and self.finished_at:
            return (self.finished_at - self.started_at).total_seconds()
        return None

    @property
    def is_terminal(self) -> bool:
        """Check if job has finished executing or was cancelled."""
        return self.status in {
            JobStatus.SUCCEEDED.value,
            JobStatus.FAILED.value,
            JobStatus.CANCELLED.value,
        }

    def calculate_gpu_hours(self) -> float:
        """Calculate GPU-hours: GPUs requested * duration in hours."""
        if self.actual_minutes is not None:
            return (self.gpus * self.actual_minutes) / 60.0
        if self.started_at and self.finished_at:
            hours = (self.finished_at - self.started_at).total_seconds() / 3600.0
            return self.gpus * hours
        return 0.0

    def __repr__(self) -> str:
        return (
            f"<Job id={self.id} team={self.team} gpus={self.gpus} "
            f"priority={self.priority} status={self.status}>"
        )
