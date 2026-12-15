import math
import os
from datetime import datetime, timezone
from typing import Optional
from sqlalchemy.orm import Session

from config.db import SessionLocal
from cloud import models as cloud_models
from cloud import services as cloud_services
from cloud.schema import NodeCreate
from jobs import models as job_models

IDLE_REAPER_MINUTES = float(os.getenv("IDLE_REAPER_MINUTES", "10"))
if not math.isfinite(IDLE_REAPER_MINUTES) or IDLE_REAPER_MINUTES < 0:
    raise ValueError("IDLE_REAPER_MINUTES must be a non-negative finite number")

PRIORITY_AGING_MINUTES = 30

PRIORITY_WEIGHT = {
    "high": 0,
    "normal": 1,
    "low": 2,
}


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _advance_launching_nodes(db: Session, now: datetime) -> None:
    cloud_services._refresh_launches(db, now)


def _complete_running_jobs(db: Session, now: datetime) -> None:
    running_jobs = (
        db.query(job_models.Job)
        .filter(job_models.Job.status == "running")
        .all()
    )

    for job in running_jobs:
        if not job.started_at:
            continue

        started_at = _ensure_utc(job.started_at)
        target_minutes = job.actual_minutes if job.actual_minutes is not None else job.estimated_minutes
        elapsed_seconds = (now - started_at).total_seconds()

        if elapsed_seconds >= target_minutes * 60:
            valid_outcomes = ("succeeded", "failed", "cancelled")
            job.status = job.outcome if job.outcome in valid_outcomes else "succeeded"
            job.finished_at = now
            job.gpu_hours = (job.gpus * elapsed_seconds) / 3600.0

            if job.node_id:
                node = (
                    db.query(cloud_models.Node)
                    .filter(cloud_models.Node.id == job.node_id)
                    .first()
                )
                if node:
                    job.cost = round((elapsed_seconds / 3600.0) * node.price_per_hour * (job.gpus / node.total_gpus), 4)
                    node.used_gpus = max(0, node.used_gpus - job.gpus)
                    if node.used_gpus == 0:
                        node.assigned_team = None
                        node.last_idle_at = now


def _queued_jobs_and_usage(db: Session) -> tuple[list[job_models.Job], dict[str, int]]:
    queued_jobs = (
        db.query(job_models.Job)
        .filter(job_models.Job.status == "queued")
        .all()
    )
    running_jobs = (
        db.query(job_models.Job)
        .filter(job_models.Job.status == "running")
        .all()
    )
    team_active_gpus: dict[str, int] = {}
    for running_job in running_jobs:
        team_active_gpus[running_job.team] = team_active_gpus.get(running_job.team, 0) + running_job.gpus
    return queued_jobs, team_active_gpus


def _next_fair_job(queued_jobs: list[job_models.Job], team_active_gpus: dict[str, int], now: datetime) -> job_models.Job:
    def sort_key(job: job_models.Job):
        submitted_at = _ensure_utc(job.submitted_at)
        wait_minutes = max(0.0, (now - submitted_at).total_seconds() / 60)
        effective_priority = max(0, PRIORITY_WEIGHT.get(job.priority, 1) - int(wait_minutes / PRIORITY_AGING_MINUTES))
        return effective_priority, team_active_gpus.get(job.team, 0), submitted_at, job.id

    return min(queued_jobs, key=sort_key)


def _assign_queued_jobs(db: Session, now: datetime) -> None:
    queued_jobs, team_active_gpus = _queued_jobs_and_usage(db)
    if not queued_jobs:
        return
    ready_nodes = (
        db.query(cloud_models.Node)
        .filter(
            cloud_models.Node.status == "ready",
            cloud_models.Node.used_gpus < cloud_models.Node.total_gpus,
        )
        .all()
    )
    if not ready_nodes:
        return

    while queued_jobs:
        job = _next_fair_job(queued_jobs, team_active_gpus, now)
        queued_jobs.remove(job)
        # Filter nodes that fit GPU count AND satisfy single-team isolation
        candidates = [
            node
            for node in ready_nodes
            if node.free_gpus >= job.gpus
            and (node.assigned_team is None or node.assigned_team == job.team)
        ]

        if not candidates:
            continue

        # Best-fit: prefer an already-claimed team node first, then tightest free GPU fit
        candidates.sort(
            key=lambda n: (
                0 if n.assigned_team == job.team else 1,
                n.free_gpus - job.gpus,
            )
        )
        chosen = candidates[0]

        # Place job on chosen node
        job.status = "running"
        job.node_id = chosen.id
        job.started_at = now

        chosen.assigned_team = job.team
        chosen.used_gpus += job.gpus
        chosen.last_idle_at = None

        team_active_gpus[job.team] = team_active_gpus.get(job.team, 0) + job.gpus


def _launch_for_queued_jobs(db: Session, now: datetime) -> None:
    queued_jobs, team_active_gpus = _queued_jobs_and_usage(db)
    alive_nodes = db.query(cloud_models.Node).filter(
        cloud_models.Node.status.in_(cloud_services.ALIVE_STATUSES)
    ).all()
    launching_capacity = [
        [node.free_gpus, node.assigned_team]
        for node in alive_nodes if node.status == "launching"
    ]
    alive_count = len(alive_nodes)

    while queued_jobs:
        job = _next_fair_job(queued_jobs, team_active_gpus, now)
        queued_jobs.remove(job)
        candidates = [capacity for capacity in launching_capacity
                      if capacity[0] >= job.gpus and capacity[1] in (None, job.team)]
        if candidates:
            capacity = min(candidates, key=lambda item: item[0] - job.gpus)
        else:
            if alive_count >= cloud_services.MAX_NODES:
                continue
            node_type = next((name for name, spec in cloud_models.NODE_SPECIFICATIONS.items()
                              if spec["gpus"] >= job.gpus), None)
            if node_type is None:
                continue
            try:
                node = cloud_services._create_node(db, NodeCreate(node_type=node_type), now)
            except cloud_services.CapacityUnavailable:
                break
            capacity = [node.total_gpus, None]
            launching_capacity.append(capacity)
            alive_count += 1
        capacity[0] -= job.gpus
        capacity[1] = job.team
        team_active_gpus[job.team] = team_active_gpus.get(job.team, 0) + job.gpus


def _reap_idle_nodes(db: Session, now: datetime) -> None:
    idle_nodes = (
        db.query(cloud_models.Node)
        .filter(
            cloud_models.Node.status == "ready",
            cloud_models.Node.used_gpus == 0,
            cloud_models.Node.last_idle_at.isnot(None),
        )
        .all()
    )

    for node in idle_nodes:
        last_idle = _ensure_utc(node.last_idle_at)
        if (now - last_idle).total_seconds() > IDLE_REAPER_MINUTES * 60:
            node.status = "terminated"
            node.terminated_at = now
            node.total_cost = node.price_per_hour * max(
                600.0, cloud_services._elapsed_seconds(node.launched_at, now)
            ) / 3600.0


def broker_tick(now: Optional[datetime] = None) -> None:
    """Runs one complete scheduling and node reconciliation pass."""
    current_time = _ensure_utc(now or datetime.now(timezone.utc))
    db = SessionLocal()

    try:
        print('Running broker tick at', current_time)
        cloud_services._lock_provider(db)
        _advance_launching_nodes(db, current_time)
        _complete_running_jobs(db, current_time)
        db.flush()
        _assign_queued_jobs(db, current_time)
        db.flush()
        _reap_idle_nodes(db, current_time)
        db.flush()
        _launch_for_queued_jobs(db, current_time)
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()