from typing import List, Optional
from datetime import datetime
from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Query,
    Response,
    UploadFile,
    status,
)
from sqlalchemy.orm import Session

from config.db import get_db
from auth.jwt import get_current_user
from auth.schema import TokenData
from . import services
from .models import JobPriority, JobStatus
from .schema import JobCreate, JobResponse, JobSummary, CostReportResponse

router = APIRouter(tags=["Jobs"], prefix="/api/jobs")


@router.post("", response_model=JobResponse, status_code=status.HTTP_201_CREATED)
def submit_job(
    request: JobCreate,
    response: Response,
    db: Session = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    """
    Submit a job to the Job Broker.

    **Authentication Required**: User must be logged in.
    """
    job, created = services.submit_job(db, request, current_user)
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
    current_user: TokenData = Depends(get_current_user),
):
    """
    List jobs across the system with optional filters.

    **Authentication Required**: User must be logged in.
    """
    return services.list_jobs(
        db,
        current_user=current_user,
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
    current_user: TokenData = Depends(get_current_user),
):
    """
    List currently queued jobs awaiting placement on a node.
    Ordered by priority (high > normal > low) and submission time (FIFO).

    **Authentication Required**: User must be logged in.
    """
    return services.get_queue(
        db,
        current_user=current_user,
        team=team,
        skip=skip,
        limit=limit,
    )


@router.get("/cost-report", response_model=CostReportResponse)
def get_cost_report(
    start_time: datetime = Query(..., description="Cost report start time (UTC)"),
    end_time: datetime = Query(..., description="Cost report end time (UTC)"),
    db: Session = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    """
    Generate a cost report for a time window.

    **Authentication Required**: User must be logged in.
    """
    return services.get_cost_report(db, start_time, end_time, current_user)


@router.delete("/all", status_code=status.HTTP_200_OK)
def delete_all_jobs(
    db: Session = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    """
    Delete all job records from the database.

    **Authentication Required**: Admin privileges required.
    """
    return services.delete_all_jobs(db, current_user)


@router.get("/{job_id}", response_model=JobResponse)
def get_job_details(
    job_id: str,
    db: Session = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    """
    Retrieve detailed information for a single job by its ID.

    **Authentication Required**: User must be logged in.
    """
    return services.get_job_or_404(db, job_id, current_user)


@router.post("/{job_id}/cancel", response_model=JobResponse)
def cancel_job(
    job_id: str,
    reason: Optional[str] = Query(None, description="Optional cancellation reason"),
    db: Session = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    """
    Cancel a queued or running job.
    If the job was running, releases its GPUs on the node.

    **Authentication Required**: User must be logged in.
    """
    return services.cancel_job(db, job_id, current_user, reason=reason)


@router.delete("/{job_id}", status_code=status.HTTP_200_OK)
def delete_job(
    job_id: str,
    db: Session = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    """
    Delete a completed, failed, or cancelled job record.
    Active jobs must be cancelled before deletion.

    **Authentication Required**: User must be logged in.
    """
    return services.delete_job(db, job_id, current_user)


@router.post("/replay/trace", status_code=status.HTTP_200_OK)
async def replay_trace(
    file: UploadFile = File(..., description="Trace CSV file to upload and replay"),
    db: Session = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    """
    Upload and replay a trace CSV file by submitting jobs.

    CSV format: submitted_at, team, gpus, estimated_minutes, actual_minutes, priority, outcome

    **Authentication Required**: User must be logged in.
    """
    if file.filename and not file.filename.lower().endswith(".csv"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only .csv files are supported.",
        )

    raw_bytes = await file.read()
    if not raw_bytes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded CSV file is empty.",
        )

    try:
        csv_content = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="CSV file must be UTF-8 encoded.",
        ) from exc


@router.post("/scheduler/tick", status_code=status.HTTP_200_OK)
def trigger_scheduler_tick(
    db: Session = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    """
    Manually trigger one scheduler tick to process queued jobs and launch nodes.
    Useful for testing. Normal operation: scheduler runs automatically every 1 second.

    **Authentication Required**: User must be logged in.
    """
    from scheduler.engine import broker_tick
    broker_tick()
    return {"message": "Scheduler tick completed"}

    return services.replay_trace(db, csv_content, current_user)