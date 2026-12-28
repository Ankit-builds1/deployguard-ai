"""Incident diagnosis service."""

from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.orm import selectinload

from deployguard.database.models import HealthCheck, Project
from deployguard.database.session import get_session
from deployguard.intelligence.providers import diagnose_with_fallback
from deployguard.intelligence.rag import retrieve_similar_incidents


async def diagnose_project(slug: str) -> dict[str, Any]:
    """Diagnose a project's current endpoint states using latest evidence."""
    async with get_session() as session:
        project = await session.scalar(
            select(Project).where(Project.slug == slug).options(selectinload(Project.endpoints))
        )
        if project is None:
            return {"error": f"Project '{slug}' not found"}

        diagnoses = []
        for ep in project.endpoints:
            latest = await session.scalar(
                select(HealthCheck)
                .where(HealthCheck.endpoint_id == ep.id)
                .order_by(desc(HealthCheck.checked_at))
                .limit(1)
            )
            context = {
                "url": ep.url,
                "platform": ep.platform,
                "state": ep.current_state,
                "http_status": latest.http_status if latest else None,
                "evidence": latest.evidence if latest else {},
            }
            report = await diagnose_with_fallback(context)
            message = (
                (latest.evidence.get("runtime_error") or latest.error_message or "")
                if latest
                else ""
            )
            query = "Launch timed out" if "launch timed out" in message.lower() else message[:120]
            matches = (
                await retrieve_similar_incidents(session, query, ep.platform)
                if query.strip()
                else []
            )
            if matches:
                report.probable_causes.insert(0, matches[0]["root_cause"])
                report.recommended_actions.insert(0, matches[0]["recovery_action"])
            elif not latest or ep.current_state in {"UNKNOWN", "DEGRADED"}:
                report.confidence = min(report.confidence, 0.35)
            observed = (
                (latest.evidence.get("browser") or {}).get("dependencies", []) if latest else []
            )
            diagnoses.append(
                {
                    "observed_failed_hosts": observed,
                    "url": ep.url,
                    "knowledge": matches,
                    "report": report.model_dump(),
                }
            )

        return {"project": project.name, "slug": project.slug, "diagnoses": diagnoses}
