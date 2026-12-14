from typing import List, Optional
from datetime import datetime, timezone
from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.orm import Session

from config.db import get_db
from . import services
from .models import JobPriority, JobStatus
from .schema import JobCreate, JobResponse, JobSummary, CostReportResponse

router = APIRouter(tags=["Jobs"], prefix="/api/jobs")


@router.post("", response_model=JobResponse, status_code=status.HTTP_201_CREATED)
def submit_job(
    request: JobCreate,
    response: Response,
    db: Session = Depends(get_db),
):
    """
    Submit a job to the Job Broker.
    """
    job, created = services.submit_job(db, request)
    if not created:
        response.status_code = status.HTTP_200_OK
    return job


@router.get("", response_model=List[JobSummary])
def list_jobs(
    team: Optional[str] = Query(None, description="Filter jobs by team name"),
    status: Optional[JobStatus] = Query(None, description="Filter jobs by status"),
    priority: Optional[JobPriority] = Query(None, description="Filter jobs by priority"),
    skip: int = Query(0, ge=0, description="Pagination offset"),
    limit: int = Query(100, ge=1, le=500, description="Pagination limit"),
    db: Session = Depends(get_db),
):
    """List jobs across the system with optional filters."""
    return services.list_jobs(
        db,
        team=team,
        status_filter=status,
        priority_filter=priority,
        skip=skip,
        limit=limit,
    )


@router.get("/queue", response_model=List[JobSummary])
def get_job_queue(
    team: Optional[str] = Query(None, description="Filter queue by team name"),
    skip: int = Query(0, ge=0, description="Pagination offset"),
    limit: int = Query(100, ge=1, le=500, description="Pagination limit"),
    db: Session = Depends(get_db),
):
    """
    List currently queued jobs awaiting placement on a node.
    Ordered by priority (high > normal > low) and submission time (FIFO).
    """
    return services.get_queue(db, team=team, skip=skip, limit=limit)


@router.get("/cost-report", response_model=CostReportResponse)
def get_cost_report(
    start_time: datetime = Query(..., description="Cost report start time (UTC)"),
    end_time: datetime = Query(..., description="Cost report end time (UTC)"),
    db: Session = Depends(get_db),
):
    """
    Generate a cost report for a time window.
    
    Returns:
    - Per-team GPU-hours and costs (direct and idle-allocated)
    - Wait-time percentiles (p50, p95, p99) per team
    - Total cluster cost and idle cost
    - Job counts by outcome (succeeded, failed, cancelled)
    
    Cost Attribution:
    - Direct job cost: Charged at node rate * GPU-hours used
    - Idle node cost: Attributed to assigned team when available
    """
    return services.get_cost_report(db, start_time, end_time)


@router.get("/{job_id}", response_model=JobResponse)
def get_job_details(job_id: str, db: Session = Depends(get_db)):
    """Retrieve detailed information for a single job by its ID."""
    return services.get_job_or_404(db, job_id)


@router.post("/{job_id}/cancel", response_model=JobResponse)
def cancel_job(
    job_id: str,
    reason: Optional[str] = Query(None, description="Optional cancellation reason"),
    db: Session = Depends(get_db),
):
    """
    Cancel a queued or running job.
    If the job was running, releases its GPUs on the node.
    """
    return services.cancel_job(db, job_id, reason=reason)


@router.delete("/{job_id}", status_code=status.HTTP_200_OK)
def delete_job(job_id: str, db: Session = Depends(get_db)):
    """
    Delete a completed, failed, or cancelled job record.
    Active jobs must be cancelled before deletion.
    """
    return services.delete_job(db, job_id)
