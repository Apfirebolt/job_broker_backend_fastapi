import random
from math import ceil
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import HTTPException, status
from sqlalchemy import or_, select, text
from sqlalchemy.orm import Session

from auth.schema import TokenData
from jobs.models import Job, JobStatus
from .models import NODE_SPECIFICATIONS, Node, NodeStatus, ProviderState
from .schema import NodeCreate


MAX_NODES = 10
ALIVE_STATUSES = (NodeStatus.LAUNCHING.value, NodeStatus.READY.value, NodeStatus.TERMINATING.value)


class CapacityUnavailable(Exception):
    def __init__(self, retry_after: int):
        self.retry_after = retry_after
        super().__init__("Provider capacity is temporarily unavailable")


def _require_authenticated(current_user: Optional[TokenData]) -> TokenData:
    """Ensure a valid authenticated user context is present (HTTP 401)."""
    if current_user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return current_user


def _is_admin(user: TokenData) -> bool:
    return bool(getattr(user, "is_admin", False))


def _assert_node_access(node: Node, current_user: TokenData) -> None:
    """Ensure user is admin or node is unassigned / belongs to user's team (HTTP 403)."""
    if _is_admin(current_user):
        return

    if node.assigned_team is None:
        return

    user_team = getattr(current_user, "team", None)
    if not user_team or node.assigned_team != user_team:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"You are not authorized to access or modify node '{node.id}' assigned to team '{node.assigned_team}'.",
        )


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


def launch_node(
    db: Session,
    request: NodeCreate,
    current_user: Optional[TokenData],
) -> Node:
    user = _require_authenticated(current_user)

    requested_team = getattr(request, "assigned_team", None)
    if requested_team and not _is_admin(user):
        user_team = getattr(user, "team", None)
        if not user_team or requested_team != user_team:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"You are not authorized to provision nodes for team '{requested_team}'.",
            )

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


def list_nodes(db: Session, current_user: Optional[TokenData]) -> list[Node]:
    user = _require_authenticated(current_user)
    _lock_provider(db)
    _refresh_launches(db, utcnow())

    stmt = select(Node).order_by(Node.launched_at, Node.id)
    if not _is_admin(user):
        user_team = getattr(user, "team", None)
        if user_team:
            stmt = stmt.where(or_(Node.assigned_team == user_team, Node.assigned_team.is_(None)))
        else:
            stmt = stmt.where(Node.assigned_team.is_(None))

    nodes = db.scalars(stmt).all()
    db.commit()
    return nodes


def get_node(
    db: Session,
    node_id: str,
    current_user: Optional[TokenData],
) -> Node:
    user = _require_authenticated(current_user)
    _lock_provider(db)
    _refresh_launches(db, utcnow())
    node = db.get(Node, node_id)
    if node is None:
        db.commit()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Node not found")

    db.commit()
    _assert_node_access(node, user)
    return node


def terminate_node(
    db: Session,
    node_id: str,
    current_user: Optional[TokenData],
) -> Node:
    user = _require_authenticated(current_user)
    _lock_provider(db)
    now = utcnow()
    _refresh_launches(db, now)
    node = db.scalar(select(Node).where(Node.id == node_id).with_for_update())
    if node is None:
        db.commit()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Node not found")

    try:
        _assert_node_access(node, user)
    except HTTPException:
        db.commit()
        raise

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

def delete_all_nodes(
    db: Session,
    current_user: Optional[TokenData],
) -> None:
    """Delete all nodes and jobs - acts as a reset button."""
    user = _require_authenticated(current_user)
    _lock_provider(db)
    now = utcnow()
    _refresh_launches(db, now)

    # First delete all jobs (they may have foreign key references to nodes)
    db.query(Job).delete()
    
    # Then delete all nodes
    stmt = select(Node).with_for_update()
    nodes = db.scalars(stmt).all()
    for node in nodes:
        db.delete(node)

    db.commit()


def delete_terminated_nodes(
    db: Session,
    current_user: Optional[TokenData],
) -> None:
    """Delete all terminated nodes."""
    user = _require_authenticated(current_user)
    _lock_provider(db)
    now = utcnow()
    _refresh_launches(db, now)

    stmt = select(Node).where(Node.status.in_((NodeStatus.TERMINATED.value, NodeStatus.FAILED.value))).with_for_update()
    nodes = db.scalars(stmt).all()
    for node in nodes:
        db.delete(node)

    db.commit()