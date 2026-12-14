from datetime import datetime, timezone
from typing import List, Optional, Tuple

from sqlalchemy import desc, asc
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .models import Job, JobPriority, JobStatus
from .schema import JobCreate


def get_job_by_id(db: Session, job_id: str) -> Optional[Job]:
    """Retrieve a single job by its UUID."""
    return db.query(Job).filter(Job.id == job_id).first()


def get_job_by_idempotency_key(db: Session, idempotency_key: str) -> Optional[Job]:
    """Retrieve an existing job by its client-supplied idempotency key."""
    return db.query(Job).filter(Job.idempotency_key == idempotency_key).first()


def create_job(db: Session, job_in: JobCreate) -> Tuple[Job, bool]:
    """
    Create a new job or return existing job if idempotency_key matches.
    Returns: (job, created_flag)
    """
    if job_in.idempotency_key is not None:
        existing = get_job_by_idempotency_key(db, job_in.idempotency_key)
        if existing:
            return existing, False

    job = Job(
        idempotency_key=job_in.idempotency_key,
        team=job_in.team,
        gpus=job_in.gpus,
        estimated_minutes=job_in.estimated_minutes,
        actual_minutes=job_in.actual_minutes,
        priority=job_in.priority.value,
        status=JobStatus.QUEUED.value,
        outcome=job_in.outcome,
        submitted_at=job_in.submitted_at or datetime.now(timezone.utc),
    )
    db.add(job)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        if job_in.idempotency_key is not None:
            existing = get_job_by_idempotency_key(db, job_in.idempotency_key)
            if existing is not None:
                return existing, False
        raise
    db.refresh(job)
    return job, True


def list_jobs(
    db: Session,
    team: Optional[str] = None,
    status: Optional[JobStatus] = None,
    priority: Optional[JobPriority] = None,
    skip: int = 0,
    limit: int = 100,
) -> List[Job]:
    """Query jobs with optional filtering by team, status, or priority."""
    query = db.query(Job)
    if team:
        query = query.filter(Job.team == team)
    if status:
        query = query.filter(Job.status == status.value)
    if priority:
        query = query.filter(Job.priority == priority.value)

    return query.order_by(desc(Job.submitted_at)).offset(skip).limit(limit).all()


def delete_all_jobs(db: Session) -> None:
    """Permanently delete all job records from the database."""
    db.query(Job).delete()
    db.commit()


def list_queue(
    db: Session,
    team: Optional[str] = None,
    skip: int = 0,
    limit: int = 100,
) -> List[Job]:
    """
    Query currently queued jobs ordered by priority (high > normal > low)
    and submission time (FIFO within same priority).
    """
    query = db.query(Job).filter(Job.status == JobStatus.QUEUED.value)
    if team:
        query = query.filter(Job.team == team)

    # Custom priority ordering: high first, then normal, then low
    priority_order = (
        Job.priority == JobPriority.HIGH.value,
        Job.priority == JobPriority.NORMAL.value,
        Job.priority == JobPriority.LOW.value,
    )
    return (
        query.order_by(
            desc(Job.priority == JobPriority.HIGH.value),
            desc(Job.priority == JobPriority.NORMAL.value),
            asc(Job.submitted_at),
        )
        .offset(skip)
        .limit(limit)
        .all()
    )


def cancel_job(
    db: Session,
    job: Job,
    reason: Optional[str] = None,
    current_time: Optional[datetime] = None,
) -> Job:
    """
    Cancel a job that is either queued or running.
    If the job was running, updates the assigned node's GPU usage.
    """
    now = current_time or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    was_running = job.status == JobStatus.RUNNING.value
    job.status = JobStatus.CANCELLED.value
    job.finished_at = now
    job.error_message = reason or "Job cancelled by user"

    # If the job was running on a node, release node capacity
    if was_running and job.node:
        job.node.used_gpus = max(0, job.node.used_gpus - job.gpus)
        if job.node.used_gpus == 0:
            job.node.assigned_team = None
            job.node.last_idle_at = now

    # Compute GPU-hours and cost for the portion that ran
    if job.started_at:
        started_at = job.started_at
        if started_at.tzinfo is None:
            started_at = started_at.replace(tzinfo=timezone.utc)
        hours = max(0.0, (now - started_at).total_seconds() / 3600.0)
        job.gpu_hours = job.gpus * hours

    db.commit()
    db.refresh(job)
    return job


def delete_job(db: Session, job: Job) -> None:
    """Permanently delete a job record from the database."""
    db.delete(job)
    db.commit()
