from typing import List, Optional, Tuple
from datetime import datetime, timezone
from fastapi import HTTPException, status
from sqlalchemy.orm import Session

import csv
import io
from auth.schema import TokenData
from cloud import services as cloud_services
from cloud.models import Node
from . import db as jobs_db
from .models import Job, JobPriority, JobStatus
from .schema import JobCreate, CostReportResponse, CostReportItem


VALID_GPUS = {1, 2, 4, 8}
REQUIRED_CSV_COLUMNS = {
    "submitted_at",
    "team",
    "gpus",
    "estimated_minutes",
    "actual_minutes",
    "priority",
    "outcome",
}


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


def _require_admin(current_user: Optional[TokenData]) -> TokenData:
    """Ensure the authenticated user has admin privileges (HTTP 403)."""
    user = _require_authenticated(current_user)
    if not _is_admin(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin privileges are required for this action.",
        )
    return user


def _assert_team_access(target_team: str, current_user: Optional[TokenData]) -> None:
    """Ensure the user belongs to target_team or is an admin (HTTP 403)."""
    user = _require_authenticated(current_user)
    if _is_admin(user):
        return

    user_team = getattr(user, "team", None)
    if not user_team or user_team != target_team:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"You are not authorized to access or modify resources for team '{target_team}'.",
        )


def submit_job(
    db: Session,
    job_in: JobCreate,
    current_user: Optional[TokenData],
) -> Tuple[Job, bool]:
    """
    Submits a job. Validates auth, team ownership, input, and enforces idempotency.
    Returns: (job, created_flag)
    """
    _assert_team_access(job_in.team, current_user)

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


def get_job_or_404(
    db: Session,
    job_id: str,
    current_user: Optional[TokenData],
) -> Job:
    """Retrieve job by ID, verify team access, or raise HTTP 401/403/404."""
    _require_authenticated(current_user)
    job = jobs_db.get_job_by_id(db, job_id)
    if not job:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Job with ID '{job_id}' not found.",
        )

    _assert_team_access(job.team, current_user)
    return job


def list_jobs(
    db: Session,
    current_user: Optional[TokenData],
    team: Optional[str] = None,
    status_filter: Optional[JobStatus] = None,
    priority_filter: Optional[JobPriority] = None,
    skip: int = 0,
    limit: int = 100,
) -> List[Job]:
    """List jobs with pagination and optional filters scoped by user permissions."""
    user = _require_authenticated(current_user)

    if not _is_admin(user):
        user_team = getattr(user, "team", None)
        if team and team != user_team:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"You are not authorized to view jobs for team '{team}'.",
            )
        team = user_team

    return jobs_db.list_jobs(
        db,
        team=team,
        status=status_filter,
        priority=priority_filter,
        skip=skip,
        limit=limit,
    )


def delete_all_jobs(db: Session, current_user: Optional[TokenData]) -> dict:
    """Delete all job records from the database (Admin only)."""
    _require_admin(current_user)
    jobs_db.delete_all_jobs(db)
    return {"message": "All jobs deleted successfully."}


def get_queue(
    db: Session,
    current_user: Optional[TokenData],
    team: Optional[str] = None,
    skip: int = 0,
    limit: int = 100,
) -> List[Job]:
    """Get active queued jobs ordered by priority and submission time."""
    user = _require_authenticated(current_user)

    if not _is_admin(user):
        user_team = getattr(user, "team", None)
        if team and team != user_team:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"You are not authorized to view queue items for team '{team}'.",
            )
        team = user_team

    return jobs_db.list_queue(db, team=team, skip=skip, limit=limit)


def cancel_job(
    db: Session,
    job_id: str,
    current_user: Optional[TokenData],
    reason: Optional[str] = None,
) -> Job:
    """
    Cancel a queued or running job owned by the user's team (or any team for admins).
    Terminal jobs (succeeded, failed, cancelled) cannot be cancelled.
    """
    _require_authenticated(current_user)
    cloud_services._lock_provider(db)
    job = get_job_or_404(db, job_id, current_user)

    if job.is_terminal:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Cannot cancel job '{job_id}' because it is already in terminal state '{job.status}'.",
        )

    return jobs_db.cancel_job(db, job, reason=reason)


def delete_job(
    db: Session,
    job_id: str,
    current_user: Optional[TokenData],
) -> dict:
    """
    Delete a job record owned by the user's team.
    Only allowed for terminal jobs to preserve system integrity.
    """
    job = get_job_or_404(db, job_id, current_user)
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


def get_cost_report(
    db: Session,
    start_time: datetime,
    end_time: datetime,
    current_user: Optional[TokenData],
) -> CostReportResponse:
    """
    Generate a cost report for a time window.
    Non-admin users only see cost data for their own team.
    """
    user = _require_authenticated(current_user)
    is_admin = _is_admin(user)
    user_team = getattr(user, "team", None)

    if start_time.tzinfo is None:
        start_time = start_time.replace(tzinfo=timezone.utc)
    if end_time.tzinfo is None:
        end_time = end_time.replace(tzinfo=timezone.utc)

    jobs_query = db.query(Job).filter(
        Job.finished_at.isnot(None),
        Job.finished_at >= start_time,
        Job.finished_at <= end_time,
    )
    nodes_query = db.query(Node).filter(
        Node.terminated_at.isnot(None),
        Node.terminated_at >= start_time,
        Node.terminated_at <= end_time,
    )

    if not is_admin:
        jobs_query = jobs_query.filter(Job.team == user_team)
        nodes_query = nodes_query.filter(Node.assigned_team == user_team)

    completed_jobs = jobs_query.all()
    nodes_in_window = nodes_query.all()

    team_data: dict[str, dict] = {}

    for job in completed_jobs:
        team = job.team
        if team not in team_data:
            team_data[team] = {
                "gpu_hours": 0.0,
                "direct_job_cost": 0.0,
                "wait_times": [],
                "total_jobs": 0,
                "succeeded_jobs": 0,
                "failed_jobs": 0,
                "cancelled_jobs": 0,
                "idle_allocated_cost": 0.0,
            }

        team_data[team]["gpu_hours"] += job.gpu_hours or 0.0
        team_data[team]["direct_job_cost"] += job.cost or 0.0
        team_data[team]["total_jobs"] += 1

        if job.status == JobStatus.SUCCEEDED.value:
            team_data[team]["succeeded_jobs"] += 1
        elif job.status == JobStatus.FAILED.value:
            team_data[team]["failed_jobs"] += 1
        elif job.status == JobStatus.CANCELLED.value:
            team_data[team]["cancelled_jobs"] += 1

        if job.wait_time_seconds is not None:
            team_data[team]["wait_times"].append(job.wait_time_seconds)

    total_idle_cost = 0.0
    for node in nodes_in_window:
        node_cost = node.total_cost or 0.0

        job_gpu_cost = 0.0
        for job in completed_jobs:
            if job.node_id == node.id:
                job_gpu_cost += job.cost or 0.0

        idle_cost = max(0.0, node_cost - job_gpu_cost)
        total_idle_cost += idle_cost

        if node.assigned_team and node.assigned_team in team_data:
            team_data[node.assigned_team]["idle_allocated_cost"] += idle_cost

    report_items: list[CostReportItem] = []
    total_cluster_cost = 0.0

    for team, data in sorted(team_data.items()):
        wait_times = sorted(data["wait_times"])

        p50_wait = None
        p95_wait = None
        p99_wait = None

        if wait_times:
            n = len(wait_times)
            p50_idx = max(0, int(n * 0.50) - 1)
            p95_idx = max(0, int(n * 0.95) - 1)
            p99_idx = max(0, int(n * 0.99) - 1)

            p50_wait = wait_times[p50_idx]
            p95_wait = wait_times[p95_idx]
            p99_wait = wait_times[p99_idx]

        total_team_cost = data["direct_job_cost"] + data["idle_allocated_cost"]
        total_cluster_cost += total_team_cost

        item = CostReportItem(
            team=team,
            gpu_hours=data["gpu_hours"],
            direct_job_cost=round(data["direct_job_cost"], 4),
            idle_allocated_cost=round(data["idle_allocated_cost"], 4),
            total_cost=round(total_team_cost, 4),
            total_jobs=data["total_jobs"],
            succeeded_jobs=data["succeeded_jobs"],
            failed_jobs=data["failed_jobs"],
            cancelled_jobs=data["cancelled_jobs"],
            p50_wait_time_seconds=p50_wait,
            p95_wait_time_seconds=p95_wait,
            p99_wait_time_seconds=p99_wait,
        )
        report_items.append(item)

    return CostReportResponse(
        start_time=start_time,
        end_time=end_time,
        total_cluster_cost=round(total_cluster_cost, 4),
        total_idle_cost=round(total_idle_cost, 4),
        teams=report_items,
    )


def replay_trace(
    db: Session,
    csv_content: str,
    current_user: Optional[TokenData],
) -> dict:
    """
    Parse uploaded CSV text and submit jobs into the broker.
    Non-admin users can only replay rows belonging to their own team.
    """
    user = _require_authenticated(current_user)
    is_admin = _is_admin(user)
    user_team = getattr(user, "team", None)

    jobs_created = 0
    jobs_failed = 0
    teams: set[str] = set()

    reader = csv.DictReader(io.StringIO(csv_content))

    if not reader.fieldnames or not REQUIRED_CSV_COLUMNS.issubset(
        {col.strip() for col in reader.fieldnames}
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"CSV missing required headers: {', '.join(sorted(REQUIRED_CSV_COLUMNS))}",
        )

    for row in reader:
        try:
            submitted_at = datetime.fromisoformat(
                row["submitted_at"].strip().replace("Z", "+00:00")
            )
            team = row["team"].strip()
            gpus = int(row["gpus"].strip())
            estimated_minutes = float(row["estimated_minutes"].strip())
            actual_raw = (row.get("actual_minutes") or "").strip()
            actual_minutes = float(actual_raw) if actual_raw else None
            priority = row["priority"].strip()
            outcome = (row.get("outcome") or "").strip()

            if not is_admin and team != user_team:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"Trace contains jobs for unauthorized team '{team}'.",
                )

            if not team or gpus not in VALID_GPUS or estimated_minutes <= 0:
                jobs_failed += 1
                continue

            teams.add(team)

            idempotency_key = f"trace-{submitted_at.isoformat()}-{team}-{gpus}"

            job_in = JobCreate(
                team=team,
                gpus=gpus,
                estimated_minutes=estimated_minutes,
                priority=priority,
                actual_minutes=actual_minutes,
                outcome=outcome,
                submitted_at=submitted_at,
                idempotency_key=idempotency_key,
            )

            job, created = jobs_db.create_job(db, job_in)
            if created:
                jobs_created += 1

        except HTTPException:
            raise
        except Exception:
            jobs_failed += 1

    return {
        "jobs_submitted": jobs_created,
        "jobs_failed": jobs_failed,
        "unique_teams": len(teams),
        "teams": sorted(teams),
    }