from sqlalchemy import extract, func, select
from sqlalchemy.orm import Session

from preflight.domain import JobKind, JobStatus
from preflight.models import Job


def queue_metrics(db: Session) -> str:
    status_counts = dict(
        ((kind, status), count)
        for kind, status, count in db.execute(
            select(Job.kind, Job.status, func.count()).group_by(Job.kind, Job.status)
        )
    )
    lines = [
        "# HELP preflight_jobs Jobs stored in PostgreSQL by kind and status.",
        "# TYPE preflight_jobs gauge",
    ]
    for kind in JobKind:
        for status in JobStatus:
            count = status_counts.get((kind, status), 0)
            lines.append(f'preflight_jobs{{kind="{kind}",status="{status}"}} {count}')
    now = func.clock_timestamp()
    oldest = db.scalar(
        select(extract("epoch", now - func.min(Job.available_at))).where(
            Job.status == JobStatus.QUEUED, Job.available_at <= now
        )
    )
    expired = db.scalar(
        select(func.count())
        .select_from(Job)
        .where(Job.status == JobStatus.RUNNING, Job.lease_until <= now)
    )
    lines.extend(
        [
            "# HELP preflight_oldest_ready_job_seconds Age of the oldest ready queued job.",
            "# TYPE preflight_oldest_ready_job_seconds gauge",
            f"preflight_oldest_ready_job_seconds {oldest or 0}",
            "# HELP preflight_expired_leases Running jobs available for takeover.",
            "# TYPE preflight_expired_leases gauge",
            f"preflight_expired_leases {expired}",
        ]
    )
    return "\n".join(lines) + "\n"
