from typing import List, Optional, Tuple
from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from cloud import services as cloud_services
from . import db as jobs_db
from .models import Job, JobPriority, JobStatus
from .schema import JobCreate


VALID_GPUS = {1, 2, 4, 8}


def submit_job(db: Session, job_in: JobCreate) -> Tuple[Job, bool]:
    """
    Submits a job. Validates input and enforces idempotency:
    Submitting the same client-supplied key twice does not create two jobs.
    Returns: (job, created_flag)
    """
    if job_in.gpus not in VALID_GPUS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Invalid GPU request: {job_in.gpus}. Allowed GPU counts are 1, 2, 4, or 8.",
        )

    if job_in.estimated_minutes <= 0:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="estimated_minutes must be greater than 0.",
        )

    job, created = jobs_db.create_job(db, job_in)
    return job, created


def get_job_or_404(db: Session, job_id: str) -> Job:
    """Retrieve job by ID or raise HTTP 404."""
    job = jobs_db.get_job_by_id(db, job_id)
    if not job:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Job with ID '{job_id}' not found.",
        )
    return job


def list_jobs(
    db: Session,
    team: Optional[str] = None,
    status_filter: Optional[JobStatus] = None,
    priority_filter: Optional[JobPriority] = None,
    skip: int = 0,
    limit: int = 100,
) -> List[Job]:
    """List jobs with pagination and optional filters."""
    return jobs_db.list_jobs(
        db,
        team=team,
        status=status_filter,
        priority=priority_filter,
        skip=skip,
        limit=limit,
    )


def get_queue(
    db: Session,
    team: Optional[str] = None,
    skip: int = 0,
    limit: int = 100,
) -> List[Job]:
    """Get active queued jobs ordered by priority and submission time."""
    return jobs_db.list_queue(db, team=team, skip=skip, limit=limit)


def cancel_job(db: Session, job_id: str, reason: Optional[str] = None) -> Job:
    """
    Cancel a queued or running job.
    Terminal jobs (succeeded, failed, cancelled) cannot be cancelled.
    """
    cloud_services._lock_provider(db)
    job = get_job_or_404(db, job_id)

    if job.is_terminal:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Cannot cancel job '{job_id}' because it is already in terminal state '{job.status}'.",
        )

    return jobs_db.cancel_job(db, job, reason=reason)


def delete_job(db: Session, job_id: str) -> dict:
    """
    Delete a job record. Only allowed for terminal jobs to preserve system integrity.
    """
    job = get_job_or_404(db, job_id)
    if not job.is_terminal:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Cannot delete active job '{job_id}' (status: {job.status}). Cancel it first.",
        )
    if job.idempotency_key is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cannot delete a job with an idempotency key.",
        )

    jobs_db.delete_job(db, job)
    return {"message": f"Job '{job_id}' deleted successfully."}
