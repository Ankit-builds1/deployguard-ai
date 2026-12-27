"""Availability and performance reporting backed by actual database telemetry."""

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select

from deployguard.analytics.reliability import percentile
from deployguard.database.models import DeploymentEndpoint, HealthCheck, Project
from deployguard.database.session import get_session


async def build_uptime_report(days: int = 30) -> dict[str, Any]:
    """Compute observed availability across registered endpoints over the last N days."""
    cutoff = datetime.now(UTC) - timedelta(days=days)
    async with get_session() as session:
        checks = (
            await session.scalars(
                select(HealthCheck)
                .join(DeploymentEndpoint)
                .join(Project)
                .where(
                    HealthCheck.checked_at >= cutoff,
                    Project.enabled,
                    Project.approved,
                    DeploymentEndpoint.enabled,
                    DeploymentEndpoint.approved,
                )
            )
        ).all()
        endpoints = (
            await session.scalars(
                select(DeploymentEndpoint)
                .join(Project)
                .where(
                    Project.enabled,
                    Project.approved,
                    DeploymentEndpoint.enabled,
                    DeploymentEndpoint.approved,
                )
            )
        ).all()

        total = len(checks)
        known = sum(c.classified_state != "UNKNOWN" for c in checks)
        healthy = sum(1 for c in checks if c.classified_state == "HEALTHY")
        sleeping = sum(1 for c in checks if c.classified_state == "SLEEPING")
        down = sum(1 for c in checks if c.classified_state == "DOWN")

        return {
            "window_days": days,
            "total_endpoints": len(endpoints),
            "total_checks": total,
            "inconclusive": total - known,
            "healthy_checks": healthy,
            "sleeping_checks": sleeping,
            "down_checks": down,
            "observed_availability_pct": round((healthy / known) * 100.0, 2) if known else None,
        }


async def build_performance_report(days: int = 30) -> dict[str, Any]:
    """Compute latency percentiles and platform breakdown from observed checks."""
    cutoff = datetime.now(UTC) - timedelta(days=days)
    async with get_session() as session:
        checks = (
            await session.scalars(
                select(HealthCheck)
                .join(DeploymentEndpoint)
                .join(Project)
                .where(
                    HealthCheck.checked_at >= cutoff,
                    Project.enabled,
                    Project.approved,
                    DeploymentEndpoint.enabled,
                    DeploymentEndpoint.approved,
                )
            )
        ).all()
        latencies = sorted(
            c.total_response_ms
            for c in checks
            if c.total_response_ms is not None and c.classified_state == "HEALTHY"
        )
        if not latencies:
            return {"window_days": days, "sample_count": 0, "avg_ms": None, "p95_ms": None}

        return {
            "window_days": days,
            "sample_count": len(latencies),
            "min_ms": round(latencies[0], 2),
            "avg_ms": round(sum(latencies) / len(latencies), 2),
            "p95_ms": percentile(latencies, 0.95),
            "max_ms": round(latencies[-1], 2),
        }
