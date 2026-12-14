from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict

from .models import NodeStatus, NodeType


class NodeCreate(BaseModel):
	node_type: NodeType
	is_interruptible: bool = False


class NodeResponse(BaseModel):
	model_config = ConfigDict(from_attributes=True)

	id: str
	node_type: NodeType
	total_gpus: int
	used_gpus: int
	free_gpus: int
	price_per_hour: float
	is_interruptible: bool
	status: NodeStatus
	assigned_team: Optional[str]
	launched_at: datetime
	ready_at: Optional[datetime]
	terminated_at: Optional[datetime]
	last_idle_at: Optional[datetime]
	total_cost: float
