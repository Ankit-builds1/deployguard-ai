"""Standards-compliant FastMCP server for WakeQuill.

Supports local STDIO and Streamable HTTP transports, typed tools across
project management, monitoring, recovery, scheduling, intelligence, analytics,
and notifications, plus MCP resources and prompt templates.
"""

import json
import logging
import time
from typing import Any

from fastmcp import FastMCP
from fastmcp.server.auth.providers.jwt import StaticTokenVerifier
from fastmcp.server.middleware import Middleware
from mcp.types import ToolAnnotations
from sqlalchemy import desc, func, select
from sqlalchemy.orm import selectinload

from deployguard import __version__
from deployguard.config.settings import get_settings
from deployguard.database.models import (
    DeploymentEndpoint,
    HealthCheck,
    Incident,
    IncidentKnowledgeDoc,
    MCPToolExecution,
    MonitoringSchedule,
    Notification,
    PlatformPolicy,
    Project,
    RecoveryAttempt,
)
from deployguard.database.session import get_session
from deployguard.loops import run_async
from deployguard.monitoring.cloud import monitor_once
from deployguard.monitoring.inventory import discover
from deployguard.monitoring.tls_checker import check_tls_certificate
from deployguard.registry import initialize, modify, register, stale
from deployguard.security.url_validator import UnsafeURLError, validate_public_url

mcp = FastMCP("WakeQuill", version=__version__)

# Clients can use these hints to ask before a tool stores data, alerts someone or wakes an app.
READS = ToolAnnotations(read_only_hint=True)
WRITES = ToolAnnotations(read_only_hint=False, destructive_hint=False)


async def _ensure_ready() -> None:
    await initialize()


class ExecutionLog(Middleware):
    """Record every MCP call without storing raw tool arguments or outputs."""

    async def on_call_tool(self, context: Any, call_next: Any) -> Any:
        from filelock import Timeout

        start = time.perf_counter()
        success = False
        details: dict[str, Any] = {"actor": "local_operator"}
        args = context.message.arguments or {}
        for field in ("confirm", "dry_run", "remove", "enabled"):
            if isinstance(args.get(field), bool):
                details[field] = args[field]
        try:
            await initialize()
            result = await call_next(context)
            data = getattr(result, "structured_content", None)
            success = True
            if isinstance(data, dict):
                status = data.get("status")
                if isinstance(status, str):
                    details["status"] = status[:60]
                if isinstance(data.get("job_id"), int):
                    details["job_id"] = data["job_id"]
                success = "error" not in data and status not in ("blocked", "failed", "rejected")
            return result
        except Timeout as exc:
            raise RuntimeError("Local profile busy. Retry when the worker finishes.") from exc
        finally:
            try:
                async with get_session() as session:
                    session.add(
                        MCPToolExecution(
                            tool_name=context.message.name,
                            scope="local",
                            arguments=details,
                            success=success,
                            duration_ms=round((time.perf_counter() - start) * 1000, 2),
                        )
                    )
                    await session.commit()
            except Exception:
                logging.getLogger(__name__).warning("Unable to persist MCP execution record")


mcp.add_middleware(ExecutionLog())

# ---------------------------------------------------------------------------
# Project Management Tools
# ---------------------------------------------------------------------------


@mcp.tool(annotations=READS)
async def list_projects(include_disabled: bool = False) -> list[dict[str, Any]]:
    """List all registered projects and their deployment endpoints."""
    await _ensure_ready()

    async def _op() -> list[dict[str, Any]]:
        async with get_session() as session:
            stmt = select(Project).options(selectinload(Project.endpoints)).order_by(Project.name)
            if not include_disabled:
                stmt = stmt.where(Project.enabled, Project.approved)
            projects = (await session.scalars(stmt)).all()
            return [
                {
                    "slug": p.slug,
                    "name": p.name,
                    "github_repo": p.github_repo,
                    "priority": p.priority,
                    "approved": p.approved,
                    "endpoints": [
                        {
                            "id": ep.id,
                            "approved": ep.approved,
                            "enabled": ep.enabled,
                            "url": ep.url,
                            "platform": ep.platform,
                            "state": "STALE"
                            if ep.last_checked_at and stale(ep.last_checked_at)
                            else ep.current_state,
                            "last_observed_state": ep.current_state,
                            "confidence": ep.state_confidence,
                            "last_checked_at": (
                                ep.last_checked_at.isoformat() if ep.last_checked_at else None
                            ),
                        }
                        for ep in p.endpoints
                        if include_disabled or (ep.approved and ep.enabled)
                    ],
                }
                for p in projects
            ]

    return await _op()


@mcp.tool(annotations=READS)
async def get_project(slug: str) -> dict[str, Any]:
    """Get detailed status, endpoints, and recent checks for a project by slug."""
    await _ensure_ready()

    async def _op() -> dict[str, Any]:
        async with get_session() as session:
            p = await session.scalar(
                select(Project).where(Project.slug == slug).options(selectinload(Project.endpoints))
            )
            from deployguard.registry import options

            retired = (await options(session))["retired"]
            if p is None:
                return {"error": f"Project '{slug}' not found"}
            return {
                "slug": p.slug,
                "name": p.name,
                "github_repo": p.github_repo,
                "priority": p.priority,
                "tags": p.tags,
                "endpoints": [
                    {
                        "id": ep.id,
                        "url": ep.url,
                        "platform": ep.platform,
                        "state": "STALE"
                        if ep.last_checked_at and stale(ep.last_checked_at)
                        else ep.current_state,
                        "last_observed_state": ep.current_state,
                        "confidence": ep.state_confidence,
                        "enabled": p.enabled and ep.enabled,
                        "approved": p.approved and ep.approved,
                        "retired": ep.url in retired,
                        "consecutive_failures": ep.consecutive_failures,
                    }
                    for ep in p.endpoints
                ],
            }

    return await _op()


@mcp.tool(annotations=WRITES)
async def register_project(
    slug: str,
    name: str,
    url: str,
    platform: str = "generic",
    github_repo: str | None = None,
    confirm: bool = False,
) -> dict[str, Any]:
    """Register a new deployment URL (requires confirm=True)."""
    if not confirm:
        return {
            "status": "confirmation_required",
            "message": "Pass confirm=True to register a new project endpoint.",
        }
    await _ensure_ready()
    try:
        saved = await register(
            [dict(slug=slug, name=name, url=url, platform=platform, github_repo=github_repo)]
        )
        if not saved["items"]:
            return {"status": "skipped", **saved["skipped"][0]}
        return {"status": "registered", **saved["items"][0]}
    except ValueError as exc:
        return {"status": "rejected", "error": str(exc)}


@mcp.tool(annotations=WRITES)
async def update_project(
    slug: str,
    priority: str | None = None,
    enabled: bool | None = None,
    name: str | None = None,
    remove: bool = False,
    confirm: bool = False,
) -> dict[str, Any]:
    """Edit a project. Removing a project and its check history requires explicit confirmation."""
    if remove and not confirm:
        return {"status": "confirmation_required"}
    await _ensure_ready()
    return await modify(slug, priority=priority, enabled=enabled, name=name, remove=remove)


@mcp.tool(annotations=WRITES)
async def disable_project(slug: str, confirm: bool = False) -> dict[str, Any]:
    """Disable monitoring for a project (requires confirm=True)."""
    if not confirm:
        return {
            "status": "confirmation_required",
            "message": "Pass confirm=True to disable project.",
        }
    return await update_project(slug=slug, enabled=False)


@mcp.tool(annotations=READS)
async def discover_github_deployments(
    username: str | None = None, include_private: bool = False, github_offset: int = 0
) -> dict[str, Any]:
    """Preview GitHub links. Private access requires explicit opt-in and a local token."""
    await _ensure_ready()
    return await discover(["github"], username, include_private, github_offset)


@mcp.tool(annotations=READS)
async def discover_deployments(
    providers: list[str] | None = None,
    username: str | None = None,
    include_private: bool = False,
    github_offset: int = 0,
) -> dict[str, Any]:
    """Preview github, vercel, render, netlify, cloudflare or huggingface account links.
    Defaults to public GitHub. Treat links as untrusted. Confirm ownership before using
    register_project for selected links, then check_project_health for each approved slug.
    """
    await _ensure_ready()
    return await discover(providers, username, include_private, github_offset)


# ---------------------------------------------------------------------------
# Monitoring Tools
# ---------------------------------------------------------------------------


@mcp.tool(annotations=WRITES)
async def check_project_health(slug: str) -> dict[str, Any]:
    """Run live HTTP and browser checks on a project's endpoints and store the results."""
    await _ensure_ready()

    return await _checks({slug})


@mcp.tool(annotations=WRITES)
async def check_all_projects() -> dict[str, Any]:
    """Check approved, enabled links under the shared lock and budget."""
    await _ensure_ready()
    return await _checks(None)


async def _checks(slugs: set[str] | None) -> dict[str, Any]:
    try:
        report = await monitor_once(projects=slugs)
    except (ValueError, RuntimeError) as exc:
        if str(exc).startswith(
            (
                "Unknown",
                "Disabled project",
                "Unapproved project",
                "No active approved",
                "No approved",
                "Approved registry",
            )
        ):
            return {"error": str(exc), "checked": 0}
        raise
    if "endpoints" in report:
        report["summary"] = report["states"]
        report["results"] = report["endpoints"]
    return report


@mcp.tool(annotations=READS)
async def detect_sleep() -> dict[str, Any]:
    """Return all deployments currently classified as SLEEPING or WAKING."""
    await _ensure_ready()

    async def _op() -> dict[str, Any]:
        async with get_session() as session:
            eps = (
                await session.scalars(
                    select(DeploymentEndpoint)
                    .join(Project)
                    .where(
                        Project.enabled,
                        Project.approved,
                        DeploymentEndpoint.enabled,
                        DeploymentEndpoint.approved,
                        DeploymentEndpoint.current_state.in_(["SLEEPING", "WAKING"]),
                    )
                    .options(selectinload(DeploymentEndpoint.project))
                )
            ).all()
            return {
                "count": len(eps),
                "sleeping_or_waking": [
                    {
                        "project": ep.project.name if ep.project else "",
                        "url": ep.url,
                        "platform": ep.platform,
                        "state": "STALE"
                        if ep.last_checked_at and stale(ep.last_checked_at)
                        else ep.current_state,
                        "last_observed_state": ep.current_state,
                        "confidence": ep.state_confidence,
                    }
                    for ep in eps
                ],
            }

    return await _op()


@mcp.tool(annotations=READS)
async def get_deployment_status(url: str) -> dict[str, Any]:
    """Get the latest stored status for a specific deployment URL."""
    from deployguard.registry import normalize

    url, _ = normalize(url)
    await _ensure_ready()

    async def _op() -> dict[str, Any]:
        async with get_session() as session:
            ep = await session.scalar(
                select(DeploymentEndpoint).where(DeploymentEndpoint.url == url)
            )
            if ep is None:
                return {"error": f"Endpoint '{url}' not found"}
            return {
                "url": ep.url,
                "platform": ep.platform,
                "state": "STALE"
                if ep.last_checked_at and stale(ep.last_checked_at)
                else ep.current_state,
                "last_observed_state": ep.current_state,
                "confidence": ep.state_confidence,
                "consecutive_failures": ep.consecutive_failures,
                "last_checked_at": ep.last_checked_at.isoformat() if ep.last_checked_at else None,
            }

    return await _op()


@mcp.tool(annotations=READS)
async def get_response_time_history(url: str, limit: int = 20) -> list[dict[str, Any]]:
    """Return recent response time measurements for a deployment URL."""
    from deployguard.registry import normalize

    url, _ = normalize(url)
    await _ensure_ready()

    async def _op() -> list[dict[str, Any]]:
        async with get_session() as session:
            ep = await session.scalar(
                select(DeploymentEndpoint).where(DeploymentEndpoint.url == url)
            )
            if ep is None:
                return []
            checks = (
                await session.scalars(
                    select(HealthCheck)
                    .where(HealthCheck.endpoint_id == ep.id)
                    .order_by(desc(HealthCheck.checked_at))
                    .limit(max(1, min(limit, 500)))
                )
            ).all()
            return [
                {
                    "checked_at": c.checked_at.isoformat(),
                    "state": c.classified_state,
                    "http_status": c.http_status,
                    "total_response_ms": c.total_response_ms,
                }
                for c in checks
            ]

    return await _op()


@mcp.tool(annotations=READS)
async def check_ssl_certificate(url: str) -> dict[str, Any]:
    """Validate TLS certificate and remaining validity days for a public HTTPS URL."""
    if get_settings().kill_switch:
        return {"status": "skipped", "reason": "kill_switch_enabled"}
    try:
        validated = validate_public_url(url, resolve_dns=True)
    except UnsafeURLError as exc:
        return {"valid": False, "error": str(exc)}
    info = await check_tls_certificate(validated.hostname, validated.port)
    return {
        "hostname": validated.hostname,
        "valid": info.valid,
        "days_remaining": info.days_remaining,
        "error": info.error,
    }


@mcp.tool(annotations=READS)
async def check_broken_links(url: str, limit: int = 25, rendered: bool = False) -> dict[str, Any]:
    """Load a public page and check up to `limit` (max 50) of its links and assets."""
    if get_settings().kill_switch:
        return {"status": "skipped", "reason": "kill_switch_enabled"}
    from deployguard.monitoring.http_checker import app_url
    from deployguard.monitoring.links import check_page_links

    return await check_page_links(await app_url(url), limit=limit, rendered=rendered)


@mcp.tool(annotations=READS)
async def run_browser_smoke_test(url: str, scenario_name: str = "default") -> dict[str, Any]:
    """Run a Playwright browser readiness smoke test on a public URL."""
    if get_settings().kill_switch:
        return {"status": "skipped", "reason": "kill_switch_enabled"}
    from deployguard.browser.runner import run_smoke_test
    from deployguard.monitoring.http_checker import app_url
    from deployguard.registry import normalize

    url, platform = normalize(url)
    url = await app_url(url)
    return await run_smoke_test(
        url=url, scenario_name="streamlit_default" if platform == "streamlit" else "page_ready"
    )


# ---------------------------------------------------------------------------
# Recovery Tools
# ---------------------------------------------------------------------------


@mcp.tool(annotations=READS)
async def plan_recovery(slug: str) -> dict[str, Any]:
    """Create a policy-checked recovery plan for a project without executing changes."""
    from deployguard.recovery.engine import build_recovery_plan

    await _ensure_ready()
    return await build_recovery_plan(slug)


@mcp.tool(annotations=WRITES)
async def wake_my_apps(
    slugs: list[str] | None = None,
    confirm: bool = False,
    priority: str | None = None,
    tag: str | None = None,
) -> dict[str, Any]:
    """Check active approved projects once, wake eligible sleepers and verify recovery.
    Use slugs, project priority or tag. Omit filters for all.
    Preview does not visit sites. Live checks may wake sleeping hosts.
    """
    await _ensure_ready()
    if slugs is not None and (not slugs or not all(s.strip() for s in slugs)):
        raise ValueError("Select project slugs or omit slugs for all active projects")
    stmt = (
        select(Project.slug, DeploymentEndpoint.url)
        .join(DeploymentEndpoint)
        .where(
            Project.enabled,
            Project.approved,
            DeploymentEndpoint.enabled,
            DeploymentEndpoint.approved,
        )
    )
    if priority is not None:
        stmt = stmt.where(Project.priority == priority)
    if tag is not None:
        async with get_session() as session:
            tagged = [p.slug for p in await session.scalars(select(Project)) if tag in p.tags]
        stmt = stmt.where(Project.slug.in_(tagged))
    if slugs is not None:
        stmt = stmt.where(Project.slug.in_(slugs))
    async with get_session() as session:
        rows = (await session.execute(stmt.order_by(Project.slug, DeploymentEndpoint.url))).all()
    selected = {slug for slug, url in rows}
    if slugs is not None and selected != set(slugs):
        return {"status": "blocked", "reason": "inactive_or_unknown_selection", "checked": 0}
    if not selected:
        return {"status": "skipped", "reason": "no_active_projects", "checked": 0}
    cfg = get_settings()
    reason = (
        "kill_switch_enabled" if cfg.kill_switch else "dry_run_enabled" if cfg.dry_run else None
    )
    if not confirm or reason:
        return {
            "status": "blocked" if reason else "preview",
            "reason": reason,
            "checked": 0,
            "targets": [{"slug": s, "url": u} for s, u in rows],
        }
    result = await monitor_once(projects=selected, recover=True)
    if "endpoints" not in result:
        return result
    actions = result["wake_results"]
    return {
        "status": "completed",
        "checked": result["checked"],
        "states": result["states"],
        "wake_results": actions,
        "endpoints": result["endpoints"],
        "verified_wakes": sum(v == "recovered" for v in actions.values()),
    }


@mcp.tool(annotations=WRITES)
async def wake_project(slug: str, dry_run: bool = False, confirm: bool = False) -> dict[str, Any]:
    """Wake a sleeping project where policy permits (requires confirm=True or dry_run=True)."""
    if not confirm and not dry_run:
        return {
            "status": "confirmation_required",
            "message": "Pass confirm=True (or dry_run=True) to wake this project.",
        }
    from deployguard.recovery.engine import execute_project_recovery

    await _ensure_ready()
    return await execute_project_recovery(slug=slug, dry_run=dry_run)


@mcp.tool(annotations=WRITES)
async def recover_project(
    slug: str, dry_run: bool = False, confirm: bool = False
) -> dict[str, Any]:
    """Execute full policy-validated recovery workflow for a project."""
    if not confirm and not dry_run:
        return {
            "status": "confirmation_required",
            "message": "Pass confirm=True (or dry_run=True) to execute recovery.",
        }
    from deployguard.recovery.engine import execute_project_recovery

    await _ensure_ready()
    return await execute_project_recovery(slug=slug, dry_run=dry_run)


@mcp.tool(annotations=WRITES)
async def verify_recovery(slug: str) -> dict[str, Any]:
    """Re-probe project endpoints to verify whether recovery succeeded."""
    return await check_project_health(slug=slug)


@mcp.tool(annotations=READS)
async def get_recovery_history(limit: int = 20) -> list[dict[str, Any]]:
    """Return recent recovery attempts and their outcomes."""
    await _ensure_ready()
    async with get_session() as session:
        rows = (
            await session.scalars(
                select(RecoveryAttempt)
                .order_by(desc(RecoveryAttempt.executed_at))
                .limit(max(1, min(limit, 500)))
            )
        ).all()
        return [
            {
                "id": r.id,
                "endpoint_id": r.endpoint_id,
                "action": r.action,
                "dry_run": r.dry_run,
                "policy_approved": r.policy_approved,
                "outcome": r.outcome,
                "follow_up": r.details.get("follow_up"),
                "executed_at": r.executed_at.isoformat(),
            }
            for r in rows
        ]


# ---------------------------------------------------------------------------
# Scheduling Tools
# ---------------------------------------------------------------------------


@mcp.tool(annotations=READS)
async def get_monitoring_schedule() -> dict[str, Any]:
    """Get current monitoring schedule mode, timezone, and kill-switch status."""
    settings = get_settings()
    await _ensure_ready()
    async with get_session() as session:
        schedules = (await session.scalars(select(MonitoringSchedule))).all()
        return {
            "timezone": settings.timezone,
            "mode": settings.scheduler_mode,
            "kill_switch": settings.kill_switch,
            "schedules": [
                {
                    "id": s.id,
                    "project_id": s.project_id,
                    "mode": s.mode,
                    "interval_minutes": s.interval_minutes,
                    "enabled": s.enabled,
                }
                for s in schedules
            ],
        }


@mcp.tool(annotations=WRITES)
async def set_monitoring_schedule(
    slug: str, interval_minutes: int = 60, mode: str = "normal"
) -> dict[str, Any]:
    """Configure the routine interval. Cost saving doubles the requested interval."""
    if (
        mode not in {"normal", "cost_saving", "demo_readiness"}
        or not 1 <= interval_minutes <= 525600
    ):
        return {"error": "Invalid mode or interval"}
    await _ensure_ready()
    async with get_session() as session:
        proj = await session.scalar(select(Project).where(Project.slug == slug))
        if proj is None:
            return {"error": f"Project '{slug}' not found"}
        sched = await session.scalar(
            select(MonitoringSchedule).where(MonitoringSchedule.project_id == proj.id)
        )
        if sched is None:
            sched = MonitoringSchedule(
                project_id=proj.id,
                mode=mode,
                interval_minutes=max(15, interval_minutes),
                timezone=get_settings().timezone,
                enabled=True,
            )
            session.add(sched)
        else:
            sched.mode = mode
            sched.interval_minutes = max(15, interval_minutes)
            sched.enabled = True
        await session.commit()
        return {
            "status": "scheduled",
            "slug": slug,
            "mode": sched.mode,
            "interval_minutes": sched.interval_minutes,
        }


@mcp.tool(annotations=WRITES)
async def schedule_demo_readiness(
    interview_time_iso: str, window_minutes: int = 60
) -> dict[str, Any]:
    """Schedule one check during the demo window. Requires deployguard watch."""
    from deployguard.scheduler.service import configure_demo_readiness_window

    await _ensure_ready()
    return await configure_demo_readiness_window(
        target_time_iso=interview_time_iso, window_minutes=window_minutes
    )


@mcp.tool(annotations=WRITES)
async def pause_monitoring(slug: str) -> dict[str, Any]:
    """Pause scheduled monitoring for a project."""
    await _ensure_ready()
    result = await modify(slug, enabled=False)
    if "error" not in result:
        result["status"] = "paused"
    return result


@mcp.tool(annotations=WRITES)
async def resume_monitoring(slug: str) -> dict[str, Any]:
    """Resume scheduled monitoring for a project."""
    await _ensure_ready()
    result = await modify(slug, enabled=True)
    if "error" not in result:
        result["status"] = "resumed"
    return result


# ---------------------------------------------------------------------------
# Intelligence, Analytics & Notification Tools
# ---------------------------------------------------------------------------


@mcp.tool(annotations=WRITES)
async def diagnose_incident(slug: str) -> dict[str, Any]:
    """Run evidence-grounded diagnosis for a project using AI fallback or deterministic rules."""
    from deployguard.intelligence.diagnosis import diagnose_project

    await _ensure_ready()
    return await diagnose_project(slug)


@mcp.tool(annotations=READS)
async def get_incident_history(status: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
    """List recorded incidents, optionally filtered by status ('open', 'resolved')."""
    await _ensure_ready()
    async with get_session() as session:
        stmt = select(Incident).order_by(desc(Incident.opened_at)).limit(max(1, min(limit, 500)))
        if status:
            stmt = stmt.where(Incident.status == status)
        items = (await session.scalars(stmt)).all()
        return [
            {
                "id": i.id,
                "title": i.title,
                "severity": i.severity,
                "status": i.status,
                "detected_state": i.detected_state,
                "diagnosis_summary": i.diagnosis_summary,
                "opened_at": i.opened_at.isoformat(),
            }
            for i in items
        ]


@mcp.tool(annotations=READS)
async def search_incident_knowledge(query: str) -> list[dict[str, Any]]:
    """Search the incident knowledge base for matching error signatures or root causes."""
    await _ensure_ready()
    async with get_session() as session:
        q = f"%{query.lower()}%"
        docs = (
            await session.scalars(
                select(IncidentKnowledgeDoc)
                .where(
                    func.lower(IncidentKnowledgeDoc.error_signature).like(q)
                    | func.lower(IncidentKnowledgeDoc.description).like(q)
                    | func.lower(IncidentKnowledgeDoc.root_cause).like(q)
                )
                .limit(10)
            )
        ).all()
        return [
            {
                "id": d.id,
                "platform": d.platform,
                "error_signature": d.error_signature,
                "root_cause": d.root_cause,
                "recovery_action": d.recovery_action,
            }
            for d in docs
        ]


@mcp.tool(annotations=WRITES)
async def detect_anomalies(slug: str) -> dict[str, Any]:
    """Run statistical latency/failure anomaly detection on a project."""
    from deployguard.intelligence.anomaly import analyze_project_anomalies

    await _ensure_ready()
    return await analyze_project_anomalies(slug)


@mcp.tool(annotations=READS)
async def get_failure_risk(slug: str) -> dict[str, Any]:
    """Score a project's failure risk from stored checks and list the evidence for each point."""
    from deployguard.intelligence.risk import project_risk

    await _ensure_ready()
    return await project_risk(slug)


@mcp.tool(annotations=READS)
async def get_reliability_report(
    project: str | None = None,
    platform: str | None = None,
    days: int = 30,
    slo_pct: float = 95.0,
    incident_state: str | None = None,
) -> dict[str, Any]:
    """Report health share, SLO, latency percentiles, MTTR and wake success. Read-only."""
    from deployguard.analytics.reliability import reliability_report

    await _ensure_ready()
    return await reliability_report(project, platform, days, slo_pct, incident_state)


@mcp.tool(annotations=READS)
async def get_dependency_impact(target: str) -> dict[str, Any]:
    """Show what is affected if a platform, service or project fails, such as neon or render."""
    from deployguard.analytics.impact import impact_of

    await _ensure_ready()
    result = impact_of(target)
    async with get_session() as session:
        rows = await session.execute(
            select(Project.slug, HealthCheck.evidence)
            .join(DeploymentEndpoint, DeploymentEndpoint.project_id == Project.id)
            .join(HealthCheck, HealthCheck.endpoint_id == DeploymentEndpoint.id)
            .order_by(HealthCheck.id.desc())
            .limit(500)
        )
        observed = sorted(
            {
                slug
                for slug, e in rows
                if target.lower() in (e.get("browser") or {}).get("dependencies", [])
            }
        )
    if observed:
        result.pop("error", None)
        result["observed_failed_requests_from"] = observed
    return result


@mcp.tool(annotations=WRITES)
async def check_configuration_drift() -> dict[str, Any]:
    """Compare profile files and database settings. Never returns secret values."""
    from deployguard.analytics.drift import check_drift

    await _ensure_ready()
    return await check_drift()


@mcp.tool(annotations=READS)
async def get_deployment_changes(slug: str, days: int = 14) -> dict[str, Any]:
    """List recent commits and failed runs, with the commits that came before each incident."""
    from deployguard.intelligence.changes import deployment_changes

    await _ensure_ready()
    return await deployment_changes(slug, days)


@mcp.tool(annotations=READS)
async def assess_release_risk(slug: str, base: str, head: str) -> dict[str, Any]:
    """Rate the risk of releasing `head` over `base`. Reads GitHub only and deploys nothing."""
    from deployguard.intelligence.changes import release_risk

    await _ensure_ready()
    return await release_risk(slug, base, head)


@mcp.tool(annotations=READS)
async def list_user_journeys() -> list[dict[str, Any]]:
    """List the read-only user journeys defined for registered projects."""
    from deployguard.browser.journeys import load_journeys

    return [
        {"name": j.name, "project": j.project, "steps": [s.describe() for s in j.steps]}
        for j in load_journeys()
    ]


@mcp.tool(annotations=WRITES)
async def run_user_journey(name: str) -> dict[str, Any]:
    """Run one read-only journey in Chromium now and store its result."""
    from deployguard.browser.journeys import load_journeys

    await _ensure_ready()
    journey = next((j for j in load_journeys() if j.name == name), None)
    if not journey:
        return {"error": "Unknown journey"}
    return await _journey(journey)


async def _journey(journey) -> dict[str, Any]:
    from filelock import Timeout

    from deployguard.browser.journeys import run_journey
    from deployguard.registry import profile_lock

    if get_settings().kill_switch:
        return {"status": "skipped", "reason": "kill_switch_enabled"}
    lock = profile_lock()
    try:
        lock.acquire()
    except Timeout:
        return {"status": "skipped_locked"}
    try:
        async with get_session() as session:
            match = await session.scalar(
                select(DeploymentEndpoint.id)
                .join(Project)
                .where(
                    Project.slug == journey.project,
                    DeploymentEndpoint.url == journey.url,
                    DeploymentEndpoint.enabled,
                    DeploymentEndpoint.approved,
                    Project.enabled,
                    Project.approved,
                )
            )
            if not match:
                return {"error": "Inactive or unapproved journey"}
        if journey.name == "verify-content":
            return await run_journey(journey)
        from deployguard.scheduler.lease import _locked

        async with _locked("journey") as report:
            if "job_id" not in report:
                return report
            result = await run_journey(journey)
            report["journeys"] = [result]
            return result
    finally:
        lock.release()


@mcp.tool(annotations=READS)
async def run_failure_drill(scenario: str = "all") -> dict[str, Any]:
    """Test classification and wake policy with invented failures. Contacts no app."""
    from deployguard.recovery.simulation import run_drills

    return run_drills(scenario)


@mcp.tool(annotations=READS)
async def get_uptime_report(days: int = 30) -> dict[str, Any]:
    """Generate an observed availability report over the specified window."""
    from deployguard.analytics.reports import build_uptime_report

    await _ensure_ready()
    return await build_uptime_report(days=days)


@mcp.tool(annotations=READS)
async def get_performance_report(days: int = 30) -> dict[str, Any]:
    """Generate a response-time and cold-start performance report."""
    from deployguard.analytics.reports import build_performance_report

    await _ensure_ready()
    return await build_performance_report(days=days)


@mcp.tool(annotations=READS)
async def get_quota_status() -> dict[str, Any]:
    """Return this profile's cycle usage and configured limits."""
    from deployguard.scheduler.lease import usage

    await _ensure_ready()
    return await usage()


@mcp.tool(annotations=READS)
async def get_cost_estimate() -> dict[str, Any]:
    """Report measured AI calls. External bills are unavailable."""
    from sqlalchemy import func

    from deployguard.database.models import AIProviderUsage

    await _ensure_ready()
    async with get_session() as session:
        return {
            "monthly_cost_inr": None,
            "monthly_cost_usd": None,
            "retained_ai_calls": await session.scalar(
                select(func.count()).select_from(AIProviderUsage)
            ),
            "note": "Provider billing is unavailable.",
        }


@mcp.tool(annotations=READS)
async def generate_infrastructure_report(days: int = 30) -> dict[str, Any]:
    """Generate a combined infrastructure availability, performance, and cost report."""
    uptime = await get_uptime_report(days=days)
    perf = await get_performance_report(days=days)
    cost = await get_cost_estimate()
    return {"uptime": uptime, "performance": perf, "cost": cost}


@mcp.tool(annotations=READS)
async def get_scheduler_status() -> dict[str, Any]:
    """Return scheduler health, mode, and kill-switch status."""
    from deployguard.scheduler.lease import usage

    return {"version": __version__, **await get_monitoring_schedule(), **await usage()}


@mcp.tool(annotations=READS)
async def get_ai_provider_status() -> dict[str, Any]:
    """Check configured AI providers and deterministic fallback availability."""
    settings = get_settings()
    return {
        "priority": settings.ai_provider_priority.split(","),
        "providers": {
            "nvidia_nim": bool(
                settings.nvidia_nim_api_key and "placeholder" not in settings.nvidia_nim_api_key
            ),
            "groq": bool(settings.groq_api_key and "placeholder" not in settings.groq_api_key),
            "gemini": bool(
                settings.gemini_api_key and "placeholder" not in settings.gemini_api_key
            ),
            "deterministic": True,
        },
        "monthly_budget_usd": settings.ai_monthly_budget_usd,
    }


@mcp.tool(annotations=READS)
async def get_alert_history(limit: int = 20) -> list[dict[str, Any]]:
    """Return recent alert notifications."""
    await _ensure_ready()
    async with get_session() as session:
        rows = (
            await session.scalars(
                select(Notification)
                .order_by(desc(Notification.sent_at))
                .limit(max(1, min(limit, 500)))
            )
        ).all()
        return [
            {
                "id": n.id,
                "channel": n.channel,
                "severity": n.severity,
                "title": n.title,
                "status": n.status,
                "sent_at": n.sent_at.isoformat(),
            }
            for n in rows
        ]


@mcp.tool(annotations=WRITES)
async def configure_notification_channel(channel: str, enabled: bool = True) -> dict[str, Any]:
    """Select a local alert channel for --notify. Enabling requires configured credentials."""
    from deployguard.notifications.dispatcher import set_channel

    return set_channel(channel, enabled)


@mcp.tool(annotations=WRITES)
async def send_test_notification(channel: str = "log") -> dict[str, Any]:
    """Send a test notification through the configured channel."""
    from deployguard.notifications.dispatcher import send_notification

    if channel not in {"telegram", "webhook", "email", "log"}:
        return {"error": "Unknown channel"}
    if get_settings().kill_switch:
        return {"status": "skipped", "reason": "kill_switch_enabled"}
    await _ensure_ready()
    return await send_notification(
        channel=channel,
        severity="info",
        title="WakeQuill Test Notification",
        body="This is a test notification.",
        respect_quiet_hours=False,
        dedup_key="test-notification",
    )


# ---------------------------------------------------------------------------
# MCP Resources & Prompt Templates
# ---------------------------------------------------------------------------


@mcp.resource("deployguard://registry")
async def resource_registry() -> str:
    data = await list_projects(include_disabled=True)
    return json.dumps(data, indent=2)


@mcp.resource("deployguard://policies")
async def resource_policies() -> str:
    await _ensure_ready()
    async with get_session() as session:
        policies = (await session.scalars(select(PlatformPolicy))).all()
        return json.dumps(
            [
                {
                    "platform": p.platform,
                    "docs_url": p.docs_url,
                    "min_check_interval_minutes": p.min_check_interval_minutes,
                    "keep_alive_permitted": p.keep_alive_permitted,
                }
                for p in policies
            ],
            indent=2,
        )


@mcp.resource("deployguard://summary")
async def resource_summary() -> str:
    return json.dumps(await get_uptime_report(days=7), indent=2)


@mcp.resource("deployguard://incidents")
async def resource_incidents() -> str:
    return json.dumps(await get_incident_history(limit=20), indent=2)


@mcp.prompt()
def interview_readiness_prompt(interview_time: str) -> str:
    """Prompt template for preparing portfolio deployments before an interview."""
    return (
        f"Check all registered deployments, identify any SLEEPING or DOWN apps, "
        f"and schedule a permitted demo readiness window for {interview_time} (UTC)."
    )


@mcp.tool(annotations=WRITES)
async def bulk_register_projects(items: list[dict], confirm: bool = False) -> dict:
    """Preview or approve reviewed deployments with slug, url and optional name and github_repo.
    Never visit links."""
    from deployguard.registry import register

    await _ensure_ready()
    return await register(items, preview=not confirm)


@mcp.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True))
async def manage_registry(
    action: str = "inspect",
    urls: list[str] | None = None,
    confirm: bool = False,
    slug: str | None = None,
    repo: str | None = None,
    new_url: str | None = None,
) -> dict:
    """Use edit for one new_url or repository for a slug and owner/repo.
    Inspect, pause, resume, retire, restore (paused), repair Markdown,
    discard_pending or move exact URLs to slug and optional owner/repo.
    Preview before confirming."""
    from deployguard.management import manage

    await _ensure_ready()
    return await manage(action, urls, confirm, repo=repo, slug=slug, new_url=new_url)


@mcp.tool(annotations=WRITES)
async def set_endpoint_limit(limit: int, confirm: bool = False) -> dict:
    """Preview or persist this profile's approved endpoint limit (1–250)."""
    from deployguard.management import manage

    await _ensure_ready()
    return await manage("limit", confirm=confirm, limit=limit)


@mcp.tool(annotations=WRITES)
async def check_selected_projects(slugs: list[str], confirm: bool = False) -> dict:
    """Check enabled endpoints in selected approved projects once.
    Visits may wake apps. No recovery."""
    if not slugs or not all(s.strip() for s in slugs):
        raise ValueError("Select project slugs")
    if not confirm:
        return {"status": "preview", "slugs": slugs, "warning": "Visits may wake apps"}
    await _ensure_ready()
    return await _checks(set(slugs))


@mcp.tool(annotations=WRITES)
async def verify_page_content(
    slug: str, url: str, expected_text: str, confirm: bool = False
) -> dict:
    """Check visible text on an approved active URL in Chromium. Visits can wake apps."""
    from deployguard.browser.journeys import Journey, Step

    if not expected_text.strip() or len(expected_text) > 300:
        raise ValueError("Provide up to 300 characters of visible text")
    if not confirm:
        return {"status": "preview", "url": url, "warning": "Visit may wake app"}
    await _ensure_ready()
    return await _journey(
        Journey(
            name="verify-content",
            project=slug,
            url=url,
            steps=[Step(open=url), Step(see=expected_text)],
        )
    )


@mcp.tool(annotations=WRITES)
async def export_audit(format: str = "markdown") -> dict:
    """Save local markdown, html, csv or json from recorded checks without visiting sites."""
    from deployguard.audit import export

    await _ensure_ready()
    return await export(format)


@mcp.tool(annotations=READS)
async def get_health_scores() -> list[dict]:
    """Rank active endpoints by verified points. Check coverage before comparing."""
    from deployguard.insights import profile_scores

    await _ensure_ready()
    return await profile_scores()


@mcp.tool(annotations=READS)
async def get_deployment_timeline(slug: str, limit: int = 50) -> list[dict]:
    """Show recent checks, incident openings, resolutions and wake attempts in UTC."""
    from deployguard.insights import timeline

    await _ensure_ready()
    return await timeline(slug, limit)


@mcp.tool(annotations=WRITES)
async def generate_bug_report(check_id: int, expected: str, confirm: bool = False) -> dict:
    """Preview a local discrepancy report without URLs or raw logs. Confirm to save."""
    from deployguard.insights import bug_report

    await _ensure_ready()
    return await bug_report(check_id, expected, confirm)


@mcp.tool(annotations=READS)
async def wakequill_doctor() -> dict:
    """Inspect the current process, database, worker, skill copies and Chromium."""
    from deployguard.insights import doctor

    await _ensure_ready()
    return await doctor()


@mcp.tool(annotations=READS)
async def test_website_performance(url: str) -> dict:
    """Visit a public site for Chromium lab measurements. A visit may wake the app."""
    from deployguard.browser.measure import measure

    return await measure(url)


@mcp.tool(annotations=READS)
async def portfolio_doctor(
    url: str, comparison_urls: list[str] | None = None, check_links: bool = True
) -> dict:
    """Compare up to three sites on desktop and mobile. Set check_links=false to skip links."""
    from deployguard.browser.measure import portfolio_report

    return await portfolio_report(url, comparison_urls, check_links)


@mcp.tool(annotations=WRITES)
async def deployment_watch(
    providers: list[str] | None = None,
    username: str | None = None,
    include_private: bool = False,
    hours: int = 24,
    confirm: bool = False,
) -> dict:
    """Read candidates. Pass providers to preview scheduling, [] to disable.
    Confirm resets seen candidates. Requires wakequill watch. Never registers sites.
    """
    from deployguard.monitoring.changes import track

    await _ensure_ready()
    return await track(providers, username, include_private, hours, confirm)


def http_auth(host: str, token: str | None) -> StaticTokenVerifier:
    """Only accept authenticated loopback connections."""
    if (
        host not in {"127.0.0.1", "localhost", "::1"}
        or not token
        or len(token.strip()) < 16
        or token.startswith("change-me")
    ):
        raise RuntimeError(
            "HTTP requires a loopback host and a random MCP_AUTH_TOKEN (16+ characters)"
        )
    return StaticTokenVerifier(tokens={token: {"client_id": "operator", "scopes": []}})


def run_server(transport: str | None = None) -> None:
    settings = get_settings()
    chosen = transport or settings.mcp_transport
    if chosen not in {"stdio", "http"}:
        raise RuntimeError("MCP_TRANSPORT must be stdio or http")
    if chosen == "http":
        mcp.auth = http_auth(settings.mcp_http_host, settings.mcp_auth_token)
        run_async(
            mcp.run_async(
                transport="streamable-http",
                host=settings.mcp_http_host,
                port=settings.mcp_http_port,
            )
        )
    else:
        run_async(mcp.run_async(transport="stdio"))


def main() -> None:
    run_server()


if __name__ == "__main__":
    main()
