"""Incident diagnosis service."""

from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.orm import selectinload

from deployguard.database.models import HealthCheck, Project
from deployguard.database.session import get_session
from deployguard.intelligence.providers import diagnose_with_fallback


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
            diagnoses.append({"url": ep.url, "report": report.model_dump()})

        return {"project": project.name, "slug": project.slug, "diagnoses": diagnoses}
