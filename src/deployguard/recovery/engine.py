"""Operator view of recovery. Decisions and wakes belong to the shared worker path."""

from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from deployguard.config.settings import get_settings
from deployguard.database.models import AuditLog, HealthCheck, PlatformPolicy, Project
from deployguard.database.session import get_session
from deployguard.recovery.readiness import decide, recent_attempt, registered_endpoints


async def _plan(session: AsyncSession, project: Project) -> list[dict[str, Any]]:
    registry = registered_endpoints()
    items = []
    for ep in project.endpoints:
        policy = await session.scalar(
            select(PlatformPolicy).where(PlatformPolicy.platform == ep.platform)
        )
        latest = await session.scalar(
            select(HealthCheck)
            .where(HealthCheck.endpoint_id == ep.id)
            .order_by(desc(HealthCheck.checked_at), desc(HealthCheck.id))
            .limit(1)
        )
        item: dict[str, Any] = {
            "endpoint_id": ep.id,
            "url": ep.url,
            "platform": ep.platform,
            "current_state": ep.current_state,
            "proposed_action": "none",
            "allowed": False,
            "reason": "never_checked",
            "allowed_actions": policy.supported_recovery_methods if policy else [],
            "kill_switch": get_settings().kill_switch,
        }
        items.append(item)
        if latest is None:
            continue
        listed = (project.slug, ep.platform, ep.url) in registry
        decision = decide(ep, latest, policy, listed and project.enabled and project.approved)
        item.update(allowed=decision.allowed, reason=decision.reason)
        if decision.allowed:
            item["proposed_action"] = decision.action
            if await recent_attempt(session, ep.id, "demo"):
                item.update(allowed=False, reason="cooldown")
        elif latest.classified_state not in {"HEALTHY", "SLEEPING"}:
            item["proposed_action"] = "recheck_readiness"
    return items


async def _load(session: AsyncSession, slug: str) -> Project | None:
    return await session.scalar(
        select(Project).where(Project.slug == slug).options(selectinload(Project.endpoints))
    )


async def build_recovery_plan(slug: str) -> dict[str, Any]:
    """Show what recovery would do, and why, from the last recorded check."""
    async with get_session() as session:
        project = await _load(session, slug)
        if project is None:
            return {"error": f"Project '{slug}' not found"}
        plan = await _plan(session, project)
        return {"project": project.name, "slug": project.slug, "plan": plan}


async def execute_project_recovery(slug: str, dry_run: bool = False) -> dict[str, Any]:
    """Check, wake if allowed and verify, using the same leased cycle as the cloud worker."""
    from deployguard.monitoring.cloud import monitor_once

    settings = get_settings()
    if settings.kill_switch:
        return {"status": "blocked", "reason": "kill_switch_enabled"}
    async with get_session() as session:
        project = await _load(session, slug)
        if project is None:
            return {"error": f"Project '{slug}' not found"}
        name = project.name
        if dry_run or settings.dry_run:
            outcomes = [
                {
                    "url": item["url"],
                    "action": item["proposed_action"],
                    "outcome": "dry_run_planned" if item["allowed"] else "dry_run_no_action",
                    "reason": item["reason"],
                }
                for item in await _plan(session, project)
            ]
            session.add(
                AuditLog(
                    actor="operator",
                    action="recovery:dry_run",
                    target=slug,
                    authorized=True,
                    details={"outcomes": outcomes},
                )
            )
            await session.commit()
            return {"project": name, "dry_run": True, "outcomes": outcomes}
        if not project.enabled or not project.approved:
            return {"status": "blocked", "reason": "project_not_approved"}

    report = await monitor_once(mode="demo", recover=True, projects={slug})
    if "endpoints" not in report:
        return {"status": report.get("status", "failed"), "reason": report.get("reason")}
    wakes = report["wake_results"]
    return {
        "project": name,
        "dry_run": False,
        "outcomes": [
            {
                "url": item["url"],
                "outcome": wakes.get(
                    item["url"], "already_ready" if item["state"] == "HEALTHY" else "not_ready"
                ),
                "details": {"post_state": item["state"]},
            }
            for item in report["endpoints"]
        ],
        "readiness": report["demo"],
    }
