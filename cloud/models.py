import uuid
from datetime import datetime, timezone
from enum import Enum

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    Integer,
    String
)
from sqlalchemy.orm import relationship

from config.db import Base


class NodeStatus(str, Enum):
    LAUNCHING = "launching"
    READY = "ready"
    TERMINATING = "terminating"
    TERMINATED = "terminated"
    FAILED = "failed"


class NodeType(str, Enum):
    GPU_S = "gpu-s"
    GPU_M = "gpu-m"
    GPU_L = "gpu-l"


NODE_SPECIFICATIONS = {
    NodeType.GPU_S.value: {"gpus": 1, "price_per_hour": 1.00},
    NodeType.GPU_M.value: {"gpus": 4, "price_per_hour": 4.50},
    NodeType.GPU_L.value: {"gpus": 8, "price_per_hour": 8.50},
}


class ProviderState(Base):
    __tablename__ = "provider_state"

    id = Column(Integer, primary_key=True)
    capacity_unavailable_until = Column(DateTime(timezone=True), nullable=True)


class Node(Base):
    """
    Represents a cloud compute node managed by the fake cloud provider.
    """
    __tablename__ = "nodes"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    node_type = Column(String(20), nullable=False)  # gpu-s, gpu-m, gpu-l
    total_gpus = Column(Integer, nullable=False)
    used_gpus = Column(Integer, default=0, nullable=False)
    price_per_hour = Column(Float, nullable=False)
    is_interruptible = Column(Boolean, default=False, nullable=False)  # 35% of standard cost

    status = Column(
        String(20),
        default=NodeStatus.LAUNCHING.value,
        nullable=False,
        index=True,
    )

    assigned_team = Column(String(100), nullable=True, index=True)

    launched_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )
    ready_at = Column(DateTime(timezone=True), nullable=True)
    launch_transition_at = Column(DateTime(timezone=True), nullable=True)
    launch_will_fail = Column(Boolean, nullable=False, default=False, server_default="false")
    terminated_at = Column(DateTime(timezone=True), nullable=True)
    last_idle_at = Column(DateTime(timezone=True), nullable=True)  # Used by Idle Reaper

    total_cost = Column(Float, default=0.0, nullable=False)

    # Relationship to jobs running or scheduled on this node
    jobs = relationship("Job", back_populates="node", cascade="all, delete-orphan")

    @property
    def free_gpus(self) -> int:
        return max(0, self.total_gpus - self.used_gpus)

    @property
    def is_idle(self) -> bool:
        return self.status == NodeStatus.READY.value and self.used_gpus == 0

    def __repr__(self) -> str:
        return (
            f"<Node id={self.id} type={self.node_type} status={self.status} "
            f"team={self.assigned_team} free_gpus={self.free_gpus}/{self.total_gpus}>"
        )
