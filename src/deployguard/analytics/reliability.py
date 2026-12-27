"""Reliability figures from stored samples, with the limits of sampling stated beside them."""

import math
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from statistics import mean, median
from typing import Any

from sqlalchemy import select

from deployguard.database.models import (
    DeploymentEndpoint,
    HealthCheck,
    Incident,
    Project,
    RecoveryAttempt,
)
from deployguard.database.session import get_session

MIN_SLO_SAMPLES = 20


def percentile(values: list[float], share: float) -> float | None:
    """Nearest-rank percentile, so the result is always a value that was observed."""
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[max(0, math.ceil(share * len(ordered)) - 1)], 2)


def aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def slo_status(good: int, total: int, target_pct: float, rows) -> dict[str, Any]:
    allowed = total * (100 - target_pct) / 100
    failed = total - good
    result: dict[str, Any] = {
        "target_pct": target_pct,
        "conclusive_checks": total,
        "healthy_checks": good,
    }
    times = [aware(r.checked_at) for r in rows if r.classified_state != "UNKNOWN"]
    if total >= MIN_SLO_SAMPLES and max(times) - min(times) < timedelta(hours=24):
        return {**result, "met": None, "note": "Needs conclusive checks spanning at least 24 hours"}
    if total < MIN_SLO_SAMPLES:
        return {**result, "met": None, "note": f"Needs {MIN_SLO_SAMPLES} conclusive checks"}
    return {
        **result,
        "met": good / total * 100 >= target_pct,
        "error_budget_used_pct": round(failed / allowed * 100, 1) if allowed else None,
    }


async def reliability_report(
    project: str | None = None,
    platform: str | None = None,
    days: int = 30,
    slo_pct: float = 95.0,
    incident_state: str | None = None,
) -> dict[str, Any]:
    if not 1 <= days <= 365 or not 0 < slo_pct < 100:
        return {"error": "Use 1 to 365 days and an SLO between 0 and 100"}
    now = datetime.now(UTC)
    since = now - timedelta(days=days)
    async with get_session() as session:
        stmt = (
            select(DeploymentEndpoint, Project.slug)
            .join(Project)
            .where(
                Project.enabled,
                Project.approved,
                DeploymentEndpoint.approved,
                DeploymentEndpoint.enabled,
            )
        )
        if project:
            stmt = stmt.where(Project.slug == project)
        if platform:
            stmt = stmt.where(DeploymentEndpoint.platform == platform)
        endpoints = {ep.id: (ep, slug) for ep, slug in (await session.execute(stmt)).all()}
        if not endpoints:
            return {"error": "No registered endpoint matches these filters"}
        checks = (
            await session.execute(
                select(
                    HealthCheck.endpoint_id,
                    HealthCheck.checked_at,
                    HealthCheck.classified_state,
                    HealthCheck.total_response_ms,
                    HealthCheck.cold_start_ms,
                )
                .where(HealthCheck.endpoint_id.in_(endpoints), HealthCheck.checked_at >= since)
                .order_by(HealthCheck.checked_at, HealthCheck.id)
            )
        ).all()
        incident_stmt = select(Incident).where(
            Incident.endpoint_id.in_(endpoints),
            (Incident.opened_at >= since) | (Incident.status == "open"),
        )
        if incident_state:
            incident_stmt = incident_stmt.where(Incident.detected_state == incident_state)
        incidents = (await session.scalars(incident_stmt)).all()
        open_now = sum(i.status == "open" for i in incidents)
        incidents = [i for i in incidents if aware(i.opened_at) >= since]
        attempts = (
            await session.scalars(
                select(RecoveryAttempt).where(
                    RecoveryAttempt.endpoint_id.in_(endpoints),
                    RecoveryAttempt.executed_at >= since,
                    RecoveryAttempt.dry_run.is_(False),
                )
            )
        ).all()

    series: dict[int, list[Any]] = defaultdict(list)
    for row in checks:
        series[row.endpoint_id].append(row)
    states = Counter(row.classified_state for row in checks)
    conclusive = len(checks) - states["UNKNOWN"]
    # Response time of a sleep screen or an error page says nothing about the app.
    latency = [
        row.total_response_ms
        for row in checks
        if row.classified_state == "HEALTHY" and row.total_response_ms is not None
    ]
    colds = [row.cold_start_ms for row in checks if row.cold_start_ms is not None]
    gaps, delays = [], []
    for eid, rows in series.items():
        times = [aware(row.checked_at) for row in rows]
        gaps += [(b - a).total_seconds() / 3600 for a, b in zip(times, times[1:], strict=False)]
        for incident in incidents:
            if incident.endpoint_id == eid:
                opened = aware(incident.opened_at)
                before = [t for t in times if t < opened]
                if before:
                    delays.append((opened - before[-1]).total_seconds() / 60)
    repairs = [
        (aware(i.resolved_at) - aware(i.opened_at)).total_seconds() / 60
        for i in incidents
        if i.status == "resolved" and i.resolved_at
    ]
    outcomes = Counter(a.outcome for a in attempts)
    per_endpoint = []
    for eid, (ep, slug) in sorted(endpoints.items()):
        seen = Counter(row.classified_state for row in series[eid])
        usable = sum(seen.values()) - seen["UNKNOWN"]
        per_endpoint.append(
            {
                "project": slug,
                "url": ep.url,
                "platform": ep.platform,
                "checks": sum(seen.values()),
                "healthy_pct": round(seen["HEALTHY"] / usable * 100, 1) if usable else None,
                "slo": slo_status(seen["HEALTHY"], usable, slo_pct, series[eid]),
            }
        )
    return {
        "window_days": days,
        "filters": {"project": project, "platform": platform, "incident_state": incident_state},
        "samples": {
            "checks": len(checks),
            "inconclusive": states["UNKNOWN"],
            "median_gap_hours": round(median(gaps), 1) if gaps else None,
            "longest_gap_hours": round(max(gaps), 1) if gaps else None,
        },
        "states": dict(states),
        "healthy_pct": round(states["HEALTHY"] / conclusive * 100, 1) if conclusive else None,
        "failing_pct": (
            round((states["DOWN"] + states["DEGRADED"]) / conclusive * 100, 1)
            if conclusive
            else None
        ),
        "slo": slo_status(states["HEALTHY"], conclusive, slo_pct, checks),
        "response_ms": {
            "samples": len(latency),
            "p50": percentile(latency, 0.5),
            "p95": percentile(latency, 0.95),
            "p99": percentile(latency, 0.99) if len(latency) >= 100 else None,
        },
        "cold_starts": {
            "count": len(colds),
            "median_seconds": round(median(colds) / 1000, 1) if colds else None,
        },
        "incidents": {
            "opened": len(incidents),
            "open_now": open_now,
            "by_state": dict(Counter(i.detected_state for i in incidents)),
            "mttr_minutes": round(mean(repairs), 1) if repairs else None,
            "mttr_samples": len(repairs),
            "detection_delay_up_to_minutes": round(max(delays), 1) if delays else None,
        },
        "recovery": {
            "attempts": len(attempts),
            "outcomes": dict(outcomes),
            "success_pct": (
                round(outcomes["recovered"] / len(attempts) * 100, 1) if attempts else None
            ),
        },
        "endpoints": per_endpoint,
        "notes": [
            "Percentages count checks, not minutes of uptime.",
            "A sleeping app counts as not healthy because a visitor cannot use it at once.",
            "MTTR ends at the first healthy check, so it includes the wait for that check.",
            "True detection time is unknown. The delay is the gap since the previous check.",
            "P99 is shown only with 100 or more samples.",
        ],
    }
