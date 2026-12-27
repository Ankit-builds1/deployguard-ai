"""Policy-aware persistent scheduler supporting normal, demo_readiness, and cost_saving modes."""

import secrets
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select

from deployguard.config.settings import get_settings
from deployguard.database.models import (
    DeploymentEndpoint,
    MonitoringSchedule,
    PlatformPolicy,
    Project,
)
from deployguard.database.session import get_session

MODE_MULTIPLIER = {
    "normal": 1.0,
    "demo_readiness": 0.25,
    "cost_saving": 2.0,
}


def compute_backoff_seconds(attempt: int, base: float = 5.0, cap: float = 300.0) -> float:
    """Exponential backoff with bounded jitter."""
    exp = float(min(cap, base * (2 ** max(0, attempt))))
    jitter = float(secrets.SystemRandom().uniform(0, min(5.0, exp * 0.2)))
    return float(round(exp + jitter, 2))


async def configure_demo_readiness_window(
    target_time_iso: str, window_minutes: int = 60
) -> dict[str, Any]:
    """Save a one-time demo check for the local watcher."""
    settings = get_settings()
    if not 1 <= window_minutes <= 1440:
        raise ValueError("Choose a window of 1 to 1440 minutes")
    tz = ZoneInfo(settings.timezone)
    target = datetime.fromisoformat(target_time_iso)
    if target.tzinfo is None:
        target = target.replace(tzinfo=tz)

    window_start = (target - timedelta(minutes=window_minutes)).astimezone(UTC)
    window_end = (target + timedelta(minutes=15)).astimezone(UTC)

    async with get_session() as session:
        projects = (
            await session.scalars(select(Project).where(Project.enabled, Project.approved))
        ).all()
        updated = 0
        for proj in projects:
            sched = await session.scalar(
                select(MonitoringSchedule).where(MonitoringSchedule.project_id == proj.id)
            )
            if sched is None:
                sched = MonitoringSchedule(
                    project_id=proj.id,
                    mode="normal",
                    interval_minutes=60,
                    timezone=settings.timezone,
                    enabled=True,
                    demo_window_start=window_start,
                    demo_window_end=window_end,
                )
                session.add(sched)
            else:
                sched.demo_window_start = window_start
                sched.demo_window_end = window_end
            updated += 1
        await session.commit()

    return {
        "status": "configured",
        "timezone": settings.timezone,
        "window_start_utc": window_start.isoformat(),
        "window_end_utc": window_end.isoformat(),
        "projects_scheduled": updated,
        "note": "Run deployguard watch during this window for a one-time check.",
    }


async def run_scheduled_check_cycle(mode: str = "normal") -> dict[str, Any]:
    """Run the same worker as manual checks with the shared durable lease."""
    from deployguard.monitoring.cloud import monitor_once

    return await monitor_once(mode=mode)


async def get_effective_interval_minutes(platform: str, mode: str = "normal") -> int:
    """Compute policy-compliant check interval for a platform and mode."""
    async with get_session() as session:
        policy = await session.scalar(
            select(PlatformPolicy).where(PlatformPolicy.platform == platform)
        )
        base = policy.min_check_interval_minutes if policy else 60
        if mode == "demo_readiness" and policy:
            return policy.demo_window_interval_minutes
        mult = MODE_MULTIPLIER.get(mode, 1.0)
        return max(15, int(base * mult))


async def tick(notify: bool = False, recover: bool = False) -> dict:
    """Run an eligible demo or routine batch without billing empty polls."""
    from sqlalchemy import update

    from deployguard.monitoring.cloud import monitor_once
    from deployguard.monitoring.http_checker import due_endpoints

    settings = get_settings()
    (settings.project_root / "watch.heartbeat").touch()
    now = datetime.now(UTC)
    async with get_session() as session:
        pairs = (
            await session.execute(
                select(DeploymentEndpoint, Project.slug)
                .join(Project)
                .where(
                    Project.enabled,
                    Project.approved,
                    DeploymentEndpoint.approved,
                    DeploymentEndpoint.enabled,
                )
            )
        ).all()
        windows = (
            await session.scalars(
                select(MonitoringSchedule).where(
                    MonitoringSchedule.enabled,
                    MonitoringSchedule.demo_window_start <= now,
                    MonitoringSchedule.demo_window_end >= now,
                )
            )
        ).all()
        active = {s.project_id: s for s in windows}
        blocked = {
            ep.project_id
            for ep, _ in pairs
            if ep.current_state in {"RATE_LIMITED", "QUOTA_EXHAUSTED"}
            and ep.last_checked_at
            and ep.last_checked_at.replace(tzinfo=UTC) + timedelta(days=1) > now
        }
        demo = {
            ep.project_id: slug
            for ep, slug in pairs
            if ep.project_id in active and ep.project_id not in blocked
        }
        if not demo and not await due_endpoints(session, [ep for ep, _ in pairs]):
            return {"status": "idle"}
    if not demo:
        return await monitor_once(mode="cloud", notify=notify, recover=recover)
    result = await monitor_once(
        mode="demo", projects=set(demo.values()), notify=notify, recover=recover
    )
    if result.get("checked"):
        async with get_session() as session:
            for pid in demo:
                window = active[pid]
                await session.execute(
                    update(MonitoringSchedule)
                    .where(
                        MonitoringSchedule.id == window.id,
                        MonitoringSchedule.demo_window_start == window.demo_window_start,
                    )
                    .values(demo_window_start=None, demo_window_end=None)
                )
            await session.commit()
    return result
