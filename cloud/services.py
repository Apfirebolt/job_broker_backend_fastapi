import random
from math import ceil
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException, status
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from jobs.models import Job, JobStatus
from .models import NODE_SPECIFICATIONS, Node, NodeStatus, ProviderState
from .schema import NodeCreate


MAX_NODES = 10
ALIVE_STATUSES = (NodeStatus.LAUNCHING.value, NodeStatus.READY.value, NodeStatus.TERMINATING.value)


class CapacityUnavailable(Exception):
	def __init__(self, retry_after: int):
		self.retry_after = retry_after
		super().__init__("Provider capacity is temporarily unavailable")


def _start_capacity_burst() -> bool:
	return random.random() < 0.02


def utcnow() -> datetime:
	return datetime.now(timezone.utc)


def _lock_provider(db: Session) -> None:
	if db.get_bind().dialect.name == "postgresql":
		db.execute(text("SELECT pg_advisory_xact_lock(1745287931)"))


def _elapsed_seconds(start: datetime, end: datetime) -> float:
	if start.tzinfo is None:
		start = start.replace(tzinfo=timezone.utc)
	if end.tzinfo is None:
		end = end.replace(tzinfo=timezone.utc)
	return max(0.0, (end - start).total_seconds())


def _refresh_launches(db: Session, now: datetime) -> None:
	nodes = db.scalars(
		select(Node).where(
			Node.status == NodeStatus.LAUNCHING.value,
			Node.launch_transition_at <= now,
		).with_for_update()
	).all()
	for node in nodes:
		if node.launch_will_fail:
			node.status = NodeStatus.FAILED.value
			node.terminated_at = node.launch_transition_at
			node.total_cost = node.price_per_hour * max(
				600.0, _elapsed_seconds(node.launched_at, node.terminated_at)
			) / 3600.0
		else:
			node.status = NodeStatus.READY.value
			node.ready_at = node.launch_transition_at
			node.last_idle_at = node.launch_transition_at
	db.flush()


def _create_node(db: Session, request: NodeCreate, now: datetime) -> Node:
	provider_state = db.get(ProviderState, 1)
	if provider_state and provider_state.capacity_unavailable_until:
		remaining = _elapsed_seconds(now, provider_state.capacity_unavailable_until)
		if remaining > 0:
			raise CapacityUnavailable(ceil(remaining))
	if _start_capacity_burst():
		if provider_state is None:
			provider_state = ProviderState(id=1)
			db.add(provider_state)
		duration = random.uniform(60, 300)
		provider_state.capacity_unavailable_until = now + timedelta(seconds=duration)
		raise CapacityUnavailable(ceil(duration))
	spec = NODE_SPECIFICATIONS[request.node_type.value]
	will_fail = random.random() < 0.03
	# delay_minutes = 15 if will_fail else random.uniform(1, 2)
	delay_minutes = 0.1
	node = Node(
		node_type=request.node_type.value,
		total_gpus=spec["gpus"],
		used_gpus=0,
		price_per_hour=spec["price_per_hour"] * (0.35 if request.is_interruptible else 1),
		is_interruptible=request.is_interruptible,
		status=NodeStatus.LAUNCHING.value,
		launched_at=now,
		launch_transition_at=now + timedelta(minutes=0),
		launch_will_fail=will_fail,
		total_cost=0.0,
	)
	db.add(node)
	return node


def launch_node(db: Session, request: NodeCreate) -> Node:
	_lock_provider(db)
	now = utcnow()
	_refresh_launches(db, now)
	alive = db.query(Node).filter(Node.status.in_(ALIVE_STATUSES)).count()
	if alive >= MAX_NODES:
		db.commit()
		raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Node limit reached")

	try:
		node = _create_node(db, request, now)
	except CapacityUnavailable as exc:
		db.commit()
		raise HTTPException(
			status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
			detail=str(exc),
			headers={"Retry-After": str(exc.retry_after)},
		) from exc
	db.commit()
	db.refresh(node)
	return node


def list_nodes(db: Session) -> list[Node]:
	_lock_provider(db)
	_refresh_launches(db, utcnow())
	nodes = db.scalars(select(Node).order_by(Node.launched_at, Node.id)).all()
	db.commit()
	return nodes


def get_node(db: Session, node_id: str) -> Node:
	_lock_provider(db)
	_refresh_launches(db, utcnow())
	node = db.get(Node, node_id)
	if node is None:
		db.commit()
		raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Node not found")
	db.commit()
	return node


def terminate_node(db: Session, node_id: str) -> Node:
	_lock_provider(db)
	now = utcnow()
	_refresh_launches(db, now)
	node = db.scalar(select(Node).where(Node.id == node_id).with_for_update())
	if node is None:
		db.commit()
		raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Node not found")
	if node.status in (NodeStatus.TERMINATED.value, NodeStatus.FAILED.value):
		db.commit()
		return node
	active_job = db.scalar(select(Job.id).where(
		Job.node_id == node_id,
		Job.status.in_((JobStatus.QUEUED.value, JobStatus.RUNNING.value)),
	).limit(1))
	if node.used_gpus or active_job:
		db.commit()
		raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Node has active jobs")
	node.status = NodeStatus.TERMINATED.value
	node.terminated_at = now
	node.total_cost = node.price_per_hour * max(600.0, _elapsed_seconds(node.launched_at, now)) / 3600.0
	db.commit()
	db.refresh(node)
	return node
