from datetime import datetime, timezone
from sqlalchemy.orm import Session

from config.db import SessionLocal
from cloud import models as cloud_models
from cloud import services as cloud_services
from jobs import models as job_models

IDLE_REAPER_MINUTES = 10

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
        target_minutes = job.actual_minutes or job.estimated_minutes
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


def _assign_queued_jobs(db: Session, now: datetime) -> None:
    queued_jobs = (
        db.query(job_models.Job)
        .filter(job_models.Job.status == "queued")
        .all()
    )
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

    # Track current active GPUs per team for fair-share ordering
    running_jobs = (
        db.query(job_models.Job)
        .filter(job_models.Job.status == "running")
        .all()
    )
    team_active_gpus: dict[str, int] = {}
    for rj in running_jobs:
        team_active_gpus[rj.team] = team_active_gpus.get(rj.team, 0) + rj.gpus

    # Sort queue by: (1) Priority, (2) Team with fewest active GPUs, (3) FIFO submitted_at
    queued_jobs.sort(
        key=lambda j: (
            PRIORITY_WEIGHT.get(j.priority, 1),
            team_active_gpus.get(j.team, 0),
            _ensure_utc(j.submitted_at),
        )
    )

    for job in queued_jobs:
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
        if (now - last_idle).total_seconds() >= IDLE_REAPER_MINUTES * 60:
            node.status = "terminated"
            node.terminated_at = now
            node.total_cost = node.price_per_hour * max(
                600.0, cloud_services._elapsed_seconds(node.launched_at, now)
            ) / 3600.0


def broker_tick(now: datetime | None = None) -> None:
    """Runs one complete scheduling and node reconciliation pass."""
    current_time = _ensure_utc(now or datetime.now(timezone.utc))
    db = SessionLocal()

    try:
        cloud_services._lock_provider(db)
        _advance_launching_nodes(db, current_time)
        _complete_running_jobs(db, current_time)
        db.flush()
        _assign_queued_jobs(db, current_time)
        db.flush()
        _reap_idle_nodes(db, current_time)
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()