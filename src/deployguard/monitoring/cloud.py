"""Monitoring worker with optional, bounded recovery and demo verification."""

import hashlib
from collections import Counter
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from deployguard.config.settings import get_settings
from deployguard.database.models import (
    DeploymentEndpoint,
    HealthCheck,
    Incident,
    IncidentEvidence,
    PlatformPolicy,
    Project,
)
from deployguard.database.seed import sync_browser_flags
from deployguard.database.session import get_session
from deployguard.intelligence.providers import deterministic_diagnose
from deployguard.monitoring.http_checker import check_all_endpoints
from deployguard.monitoring.stages import Stages
from deployguard.notifications.dispatcher import send_notification


async def correlate(session: AsyncSession, ep: DeploymentEndpoint, hc: HealthCheck) -> str | None:
    """Keep one open incident per endpoint and retain it through uncertain checks."""
    state = hc.classified_state
    active = (
        await session.scalars(
            select(Incident)
            .where(Incident.endpoint_id == ep.id, Incident.status == "open")
            .order_by(Incident.id)
        )
    ).all()
    if state == "UNKNOWN":
        return None
    if state == "HEALTHY":
        for item in active:
            item.status, item.resolved_at = "resolved", hc.checked_at
        return None
    incident = next((i for i in active if i.detected_state == state), None)
    is_new = incident is None
    for item in active:
        if item is not incident:
            item.status, item.resolved_at = "superseded", hc.checked_at
    if incident is None:
        incident = Incident(
            endpoint_id=ep.id,
            detected_state=state,
            title=f"{ep.platform} #{ep.id} {state}",
            opened_at=hc.checked_at,
        )
        session.add(incident)
    report = deterministic_diagnose(
        {
            "platform": ep.platform,
            "state": state,
            "http_status": hc.http_status,
        }
    )
    incident.severity = "critical" if state == "DOWN" else "medium"
    incident.diagnosis_provider = report.provider_used
    incident.diagnosis_summary = " ".join(report.probable_causes)
    incident.confidence = hc.confidence
    await session.flush()
    if is_new:
        # The observation that opened the incident, so a diagnosis can be traced to it.
        session.add(
            IncidentEvidence(
                incident_id=incident.id,
                evidence_type="health_check",
                payload={
                    "health_check_id": hc.id,
                    "state": state,
                    "http_status": hc.http_status,
                    "total_response_ms": hc.total_response_ms,
                    "error": hc.error_message,
                    "evidence": hc.evidence,
                },
                recorded_at=hc.checked_at,
            )
        )
        await session.flush()
    return f"{incident.id}:{state}"


async def monitor_once(
    notify: bool = False,
    mode: str = "manual",
    *,
    recover: bool = False,
    projects: set[str] | None = None,
) -> dict[str, Any]:
    from deployguard.scheduler.lease import cycle

    if projects is not None:
        if not projects:
            return {"error": "Select at least one project", "checked": 0}
        async with get_session() as session:
            for slug in sorted(projects):
                p = await session.scalar(select(Project).where(Project.slug == slug))
                reason = None
                if not p:
                    reason = "Unknown project"
                elif not p.approved:
                    reason = "Unapproved project"
                elif not p.enabled:
                    reason = "Disabled project"
                elif not await session.scalar(
                    select(DeploymentEndpoint.id).where(
                        DeploymentEndpoint.project_id == p.id,
                        DeploymentEndpoint.enabled,
                        DeploymentEndpoint.approved,
                    )
                ):
                    reason = "No active approved endpoints"
                if reason:
                    raise ValueError(f"{reason} ({slug})")
    else:
        async with get_session() as session:
            if not await session.scalar(
                select(DeploymentEndpoint.id)
                .join(Project)
                .where(
                    Project.approved,
                    Project.enabled,
                    DeploymentEndpoint.enabled,
                    DeploymentEndpoint.approved,
                )
            ):
                return {"status": "skipped", "reason": "empty_registry", "checked": 0}
    async with cycle(mode) as result:
        if "job_id" in result:
            import asyncio

            from deployguard.observability import init_tracing

            with init_tracing().start_as_current_span("deployguard.cycle") as span:
                span.set_attribute("cycle.id", result["job_id"])
                async with asyncio.timeout(840):
                    result.update(await _execute(notify, mode, recover, projects))
            result["checked"] = result["checks_read_back"]
        return result


def _alert_lines(
    rows: list[tuple[DeploymentEndpoint, HealthCheck]],
    incidents: dict[str, str],
    restored: list[int],
    actions: dict[int, str],
    readiness: dict[str, Any],
    mode: str,
) -> dict[str, str]:
    states = Counter(hc.classified_state for _, hc in rows)
    alerts = dict(incidents)
    for eid in restored:
        alerts[f"restored:{eid}"] = f"HEALTHY after recheck or incident - #{eid}"
    for ep, hc in rows:
        if hc.classified_state == "UNKNOWN":
            alerts[f"unknown:{ep.id}"] = f"UNKNOWN - #{ep.id} needs verification"
        if hc.tls_days_remaining is not None and hc.tls_days_remaining <= 14:
            alerts[f"tls:{ep.id}"] = f"TLS expires in {hc.tls_days_remaining} days - #{ep.id}"
        if hc.total_response_ms and hc.total_response_ms > 5000:
            alerts[f"slow:{ep.id}"] = f"Slow response ({hc.total_response_ms:.0f} ms) - #{ep.id}"
    if mode == "cloud" and not alerts:
        alerts["daily"] = f"Healthy deployments: {states['HEALTHY']} of {len(rows)}"
    if readiness:
        alerts = {"score": f"Ready {readiness['ready']}/{len(rows)} ({readiness['score']}%)"}
        for url, state in readiness["links"].items():
            if state != "READY":
                alerts[url] = f"{state} {url}"
    for ep, hc in rows:
        action = actions.get(ep.id, "blocked")
        if action != "cooldown" and not action.startswith("blocked"):
            alerts[f"wake:{ep.id}:{hc.id}"] = f"{action} {ep.url} ({hc.classified_state})"
    return alerts


async def _execute(
    notify: bool, mode: str, recover: bool, projects: set[str] | None
) -> dict[str, Any]:
    """Run one cycle. Checks and persistence are required; analysis and alerts are not."""
    from deployguard.analytics.impact import shared_outages
    from deployguard.browser.journeys import run_due_journeys
    from deployguard.intelligence.risk import rising_risks
    from deployguard.recovery.readiness import demo_report, reconcile_attempts, recover_sleepers

    settings = get_settings()
    stages = Stages()
    async with get_session() as session:
        async with stages.run("registry"):
            await sync_browser_flags(session, settings.project_root / "configs/deployments.yaml")
            policies = {
                p.platform: p for p in (await session.scalars(select(PlatformPolicy))).all()
            }
        async with stages.run("monitor") as record:
            rows = await check_all_endpoints(
                session, verify=True, scheduled=mode == "cloud", projects=projects
            )
            record["checked"] = len(rows)
        if not rows:
            if mode == "cloud":
                return {
                    "states": {},
                    "telegram": "no_alerts",
                    "checks_read_back": 0,
                    "deferred": True,
                }
            raise RuntimeError("No approved deployments to monitor")
        follow_up = await reconcile_attempts(session, rows)
        actions: dict[int, str] = {}
        if recover:
            async with stages.run("recover") as record:
                candidates = [row for row in rows if row[0].id not in follow_up]
                actions = await recover_sleepers(session, candidates, policies, mode == "demo")
                updated = {ep.id: hc for ep, hc in candidates}
                rows = [(ep, updated.get(ep.id, hc)) for ep, hc in rows]
                actions.update({eid: "verification_only" for eid in follow_up})
                record["outcomes"] = dict(Counter(actions.values()))
        incidents: dict[str, str] = {}
        restored = []
        decisions: Counter[str] = Counter(actions.values())
        async with stages.run("incidents"):
            for ep, hc in rows:
                if hc.classified_state == "HEALTHY":
                    prior = await session.scalar(
                        select(Incident.id).where(
                            Incident.endpoint_id == ep.id, Incident.status == "open"
                        )
                    )
                    if prior or hc.evidence.get("attempts"):
                        restored.append(ep.id)
                key = await correlate(session, ep, hc)
                if key:
                    policy = policies.get(ep.platform)
                    blocked = (
                        settings.kill_switch or not policy or not policy.supported_recovery_methods
                    )
                    if ep.id not in actions:
                        decisions["blocked" if blocked else "approval_required"] += 1
                    host = urlparse(ep.url).hostname or "deployment"
                    incidents[key] = f"{hc.classified_state} · #{ep.id} {host}"
            await session.commit()

    # Verify the exact primary keys from this run in a separate transaction.
    ids = {hc.id for _, hc in rows}
    async with stages.run("persistence"), get_session() as reader:
        saved = set(
            (await reader.scalars(select(HealthCheck.id).where(HealthCheck.id.in_(ids)))).all()
        )
        if saved != ids or len(ids) != len(rows):
            raise RuntimeError("Health history readback mismatch")
        backend = reader.get_bind().dialect.name

    journeys: list[dict[str, Any]] = []
    risks: list[dict[str, Any]] = []
    outages: list[dict[str, Any]] = []
    readiness: dict[str, Any] = {}
    async with stages.run("journeys", optional=True) as record:
        journeys = await run_due_journeys(rows)
        record["passed"] = sum(j["passed"] for j in journeys)
        record["total"] = len(journeys)
    async with stages.run("analysis", optional=True):
        outages = shared_outages([(ep.platform, hc.classified_state) for ep, hc in rows])
        risks = await rising_risks([ep.id for ep, _ in rows])
    if mode == "demo":
        async with stages.run("readiness"):
            readiness = await demo_report(rows)

    from deployguard.observability import (
        HEALTH_CHECK_LATENCY_MS,
        HEALTH_CHECKS_TOTAL,
        RECOVERY_ATTEMPTS_TOTAL,
    )

    for ep, hc in rows:
        HEALTH_CHECKS_TOTAL.labels(ep.platform, hc.classified_state).inc()
        if hc.total_response_ms is not None:
            HEALTH_CHECK_LATENCY_MS.labels(ep.platform).observe(hc.total_response_ms)
        if ep.id in actions:
            RECOVERY_ATTEMPTS_TOTAL.labels("wake", actions[ep.id]).inc()
    states = Counter(hc.classified_state for _, hc in rows)
    delivery, delivery_error = ("no_alerts" if notify else "disabled"), None
    deliveries: dict[str, str] = {}
    if notify:
        alerts = _alert_lines(rows, incidents, restored, actions, readiness, mode)
        for journey in journeys:
            if not journey["passed"]:
                step = journey["failed_step"]
                alerts[f"journey:{journey['name']}"] = f"Journey {journey['name']} failed at {step}"
        for outage in outages:
            alerts[f"shared:{outage['platform']}"] = (
                f"{outage['affected']} of {outage['total']} {outage['platform']} apps are failing. "
                "Suspected shared cause"
            )
        # A failed alert is reported in the result, and makes the command exit nonzero.
        delivery = "failed"
        async with stages.run("notify", optional=True) as record:
            digest = hashlib.sha256("|".join(sorted(alerts)).encode()).hexdigest()[:24]
            from deployguard.notifications.dispatcher import active_channels

            channels = active_channels()
            for channel in channels:
                receipt = (
                    await send_notification(
                        channel,
                        "critical" if states["DOWN"] else "warning",
                        "WakeQuill demo readiness" if readiness else "WakeQuill status update",
                        "\n".join(alerts.values())[:3500],
                        f"demo:{min(ids)}" if readiness else f"cloud:{digest}",
                        cooldown_minutes=1380 if mode == "cloud" else 60,
                        respect_quiet_hours=not readiness,
                    )
                    if alerts
                    else {"status": "no_alerts"}
                )
                deliveries[channel] = receipt["status"]
                if channel == "telegram":
                    delivery_error = receipt.get("error")
            delivery = deliveries.get("telegram", "disabled")
            record["delivery"] = deliveries
    return {
        "timestamp": datetime.now(UTC).isoformat(),
        "database": backend,
        "checks_read_back": len(ids),
        "states": dict(states),
        "browser_checks": sum("browser" in hc.evidence for _, hc in rows),
        "http_only": sum(hc.evidence.get("verification") == "http_only" for _, hc in rows),
        "incidents": len(incidents),
        "restored": restored,
        "unverified": [ep.id for ep, hc in rows if hc.classified_state == "UNKNOWN"],
        "recovery": dict(decisions),
        "follow_up": follow_up,
        "wake_results": {ep.url: actions[ep.id] for ep, _ in rows if ep.id in actions},
        "final_check_ids": sorted(ids),
        "endpoints": [
            {
                "url": ep.url,
                "platform": ep.platform,
                "state": hc.classified_state,
                "http_status": hc.http_status,
                "response_ms": hc.total_response_ms,
                "confidence": hc.confidence,
                "evidence": hc.evidence,
                "check_id": hc.id,
            }
            for ep, hc in rows
        ],
        "journeys": journeys,
        "risks": risks,
        "shared_outages": outages,
        "demo": readiness,
        "telegram": delivery,
        "deliveries": deliveries,
        "alert_failed": notify
        and (
            not deliveries
            or any(v in {"failed", "skipped_unconfigured"} for v in deliveries.values())
        ),
        **({"telegram_error": delivery_error} if delivery_error else {}),
        "stages": stages.records,
        "failed_stages": stages.failed,
    }
