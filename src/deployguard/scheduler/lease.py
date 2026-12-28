"""Serialize workers for the lifetime of each local cycle."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

from filelock import Timeout
from sqlalchemy import func, select, update

from deployguard.config.settings import get_settings
from deployguard.database.models import JobExecution, RecoveryAttempt
from deployguard.database.session import get_session
from deployguard.registry import profile_lock


async def usage() -> dict:
    settings = get_settings()
    now = datetime.now(UTC)
    try:
        with profile_lock():
            async with get_session() as session:
                await session.execute(
                    update(JobExecution)
                    .where(
                        JobExecution.job_name == "scheduled_health_check",
                        JobExecution.status == "running",
                    )
                    .values(status="expired", finished_at=now)
                )
                await session.commit()
    except Timeout:
        pass
    async with get_session() as session:
        jobs = select(JobExecution).where(JobExecution.job_name == "scheduled_health_check")
        last = await session.scalar(jobs.order_by(JobExecution.id.desc()))
        count = await session.scalar(
            select(func.count()).select_from(
                jobs.where(
                    JobExecution.started_at
                    >= now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
                ).subquery()
            )
        )
        heartbeat = settings.project_root / "watch.heartbeat"
        return {
            "cycles": count,
            "content_checks": await session.scalar(
                select(func.count(JobExecution.id)).where(
                    JobExecution.job_name == "journey:verify-content",
                    JobExecution.started_at
                    >= now.replace(day=1, hour=0, minute=0, second=0, microsecond=0),
                )
            ),
            "cycle_limit": settings.monthly_cycles,
            "keep_alive_enabled": False,
            "watcher_recent": heartbeat.exists()
            and now.timestamp() - heartbeat.stat().st_mtime < 150,
            "last_run": None
            if not last
            else {
                "status": last.status,
                "started": last.started_at.isoformat(),
                "states": last.summary.get("states"),
                "stages": last.summary.get("stages"),
            },
        }


@asynccontextmanager
async def cycle(mode: str) -> AsyncIterator[dict[str, Any]]:
    if get_settings().kill_switch:
        yield {"status": "skipped", "reason": "kill_switch_enabled"}
        return
    lock = profile_lock()
    try:
        lock.acquire()
    except Timeout:
        yield {"status": "skipped_locked"}
        return
    try:
        async with _locked(mode) as result:
            yield result
    finally:
        lock.release()


@asynccontextmanager
async def _locked(mode: str) -> AsyncIterator[dict[str, Any]]:
    started = datetime.now(UTC)
    settings = get_settings()
    async with get_session() as session:
        # A live local owner holds the OS lock even during slow browser checks.
        await session.execute(
            update(JobExecution)
            .where(
                JobExecution.job_name == "scheduled_health_check", JobExecution.status == "running"
            )
            .values(status="expired", finished_at=started)
        )
        await session.execute(
            update(RecoveryAttempt)
            .where(RecoveryAttempt.outcome == "reserved")
            .values(outcome="interrupted")
        )
        count = await session.scalar(
            select(func.count(JobExecution.id)).where(
                JobExecution.job_name == "scheduled_health_check",
                JobExecution.started_at
                >= started.replace(day=1, hour=0, minute=0, second=0, microsecond=0),
            )
        )
        if (count or 0) >= settings.monthly_cycles:
            await session.commit()
            yield {"status": "skipped_budget", "reason": "monthly_cycle_limit"}
            return
        job = JobExecution(
            job_name="scheduled_health_check",
            mode=mode,
            status="running",
            started_at=started,
            summary={},
        )
        session.add(job)
        await session.commit()

    result: dict[str, Any] = {"job_id": job.id}
    status = "failed"
    try:
        yield result
        status = (
            "partial"
            if result.get("states", {}).get("UNKNOWN")
            or result.get("failed_stages")
            or any(not j["passed"] for j in result.get("journeys", []))
            or result.get("alert_failed")
            or result.get("telegram") in {"failed", "skipped_unconfigured"}
            else "completed"
        )
    finally:
        async with get_session() as session:
            await session.execute(
                update(JobExecution)
                .where(JobExecution.id == job.id, JobExecution.status == "running")
                .values(status=status, finished_at=datetime.now(UTC), summary=result)
            )
            await session.commit()
