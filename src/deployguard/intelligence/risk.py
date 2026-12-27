"""Explainable failure risk from stored checks. This is a rule score, not a trained prediction."""

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import desc, func, select

from deployguard.database.models import DeploymentEndpoint, HealthCheck, Incident, Project
from deployguard.database.session import get_session
from deployguard.intelligence.anomaly import detect_latency_anomalies

MIN_CHECKS = 8
WINDOW = 40
# Sleep is normal on free tiers, so it is never counted as a failure here.
FAILING = {"DOWN", "DEGRADED"}
LIMITED = {"RATE_LIMITED", "QUOTA_EXHAUSTED"}


def assess(checks: list[dict[str, Any]], incidents_14d: int = 0) -> dict[str, Any]:
    """Score one endpoint. `checks` are newest first, with state, ms and cold_start_ms."""
    known = [c for c in checks if c["state"] != "UNKNOWN"]
    if len(known) < MIN_CHECKS:
        return {
            "risk_level": "unknown",
            "score": None,
            "confidence": "none",
            "signals": [],
            "checks_used": len(known),
            "recommended_action": f"Collect at least {MIN_CHECKS} conclusive checks first.",
        }
    signals: list[dict[str, Any]] = []

    def add(name: str, points: int, evidence: str) -> None:
        signals.append({"signal": name, "points": points, "evidence": evidence})

    streak = next((i for i, c in enumerate(known) if c["state"] not in FAILING), len(known))
    if streak:
        add("failing_now", min(40, 15 + 10 * streak), f"Last {streak} conclusive checks failed")
    half = len(known) // 2
    recent = sum(c["state"] in FAILING for c in known[:half]) / half
    older = sum(c["state"] in FAILING for c in known[half:]) / (len(known) - half)
    if recent - older >= 0.15:
        add("getting_worse", 20, f"Failure share rose from {older:.0%} to {recent:.0%}")
    elif recent >= 0.25:
        add("often_failing", 15, f"{recent:.0%} of recent checks failed")
    limited = sum(c["state"] in LIMITED for c in known[:half])
    if limited:
        add("provider_limits", 10, f"{limited} recent checks hit a rate limit or quota")
    awake = [c["ms"] for c in known if c["state"] == "HEALTHY" and c["ms"] is not None]
    latency = detect_latency_anomalies(awake)
    slower = latency["is_anomaly"] and latency["latest_ms"] > latency["median_ms"]
    if known[0]["state"] == "HEALTHY" and slower:
        add(
            "slow_response",
            15,
            f"{latency['latest_ms']} ms against a median of {latency['median_ms']} ms",
        )
    if incidents_14d >= 3:
        add("repeat_incidents", 15, f"{incidents_14d} incidents in 14 days, sleep excluded")
    unknown = len(checks) - len(known)
    if unknown / len(checks) >= 0.2:
        add("often_unverified", 10, f"{unknown} of {len(checks)} checks were inconclusive")

    score = min(100, sum(s["points"] for s in signals))
    level = "high" if score >= 50 else "medium" if score >= 20 else "low"
    actions = {
        "failing_now": "Read the host's logs before trying a recovery.",
        "getting_worse": "Compare the first failure with recent commits.",
        "provider_limits": "Check the provider's quota page and lower the check interval.",
        "slow_response": "Recheck once, then look at the backend's response time.",
    }
    fallback = "Review the incident history." if signals else "Keep monitoring."
    first = max(signals, key=lambda s: s["points"])["signal"] if signals else ""
    return {
        "risk_level": level,
        "score": score,
        "confidence": "medium" if len(known) >= 20 else "low",
        "signals": signals,
        "checks_used": len(known),
        "recommended_action": actions.get(first, fallback),
    }


async def endpoint_risk(endpoint_ids: list[int]) -> dict[int, dict[str, Any]]:
    since = datetime.now(UTC) - timedelta(days=14)
    results = {}
    async with get_session() as session:
        for eid in endpoint_ids:
            rows = (
                await session.execute(
                    select(
                        HealthCheck.classified_state,
                        HealthCheck.total_response_ms,
                        HealthCheck.cold_start_ms,
                    )
                    .where(HealthCheck.endpoint_id == eid)
                    .order_by(desc(HealthCheck.checked_at), desc(HealthCheck.id))
                    .limit(WINDOW)
                )
            ).all()
            incidents = await session.scalar(
                select(func.count(Incident.id)).where(
                    Incident.endpoint_id == eid,
                    Incident.opened_at >= since,
                    Incident.detected_state.not_in(["SLEEPING", "WAKING"]),
                )
            )
            checks = [{"state": s, "ms": ms, "cold_start_ms": cold} for s, ms, cold in rows]
            results[eid] = assess(checks, incidents or 0)
    return results


async def rising_risks(endpoint_ids: list[int]) -> list[dict[str, Any]]:
    """High-risk endpoints for the cycle report."""
    assessed = await endpoint_risk(endpoint_ids)
    return [
        {"endpoint_id": eid, "score": r["score"], "signals": [s["signal"] for s in r["signals"]]}
        for eid, r in assessed.items()
        if r["risk_level"] == "high"
    ]


async def project_risk(slug: str | None = None) -> dict[str, Any]:
    async with get_session() as session:
        stmt = (
            select(DeploymentEndpoint.id, DeploymentEndpoint.url, Project.slug)
            .join(Project)
            .where(
                Project.enabled,
                Project.approved,
                DeploymentEndpoint.approved,
                DeploymentEndpoint.enabled,
            )
            .order_by(DeploymentEndpoint.id)
        )
        if slug:
            stmt = stmt.where(Project.slug == slug)
        found = (await session.execute(stmt)).all()
    if not found:
        return {"error": f"Project '{slug}' not found"}
    assessed = await endpoint_risk([row[0] for row in found])
    return {
        "method": "Rule score over stored checks. Its accuracy has not been measured.",
        "endpoints": [
            {"project": project, "url": url, **assessed[eid]} for eid, url, project in found
        ],
    }
