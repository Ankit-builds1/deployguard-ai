"""Summarize the last approved batch using only registry slugs and typed observations."""

import asyncio
import json
from pathlib import Path

import yaml
from sqlalchemy import select

from deployguard.config.settings import get_settings
from deployguard.database.models import DeploymentEndpoint, HealthCheck, JobExecution, Project
from deployguard.database.session import get_session


async def last_batch() -> list[dict]:
    path: Path = get_settings().project_root / "configs" / "deployments.yaml"
    projects = yaml.safe_load(path.read_text(encoding="utf8"))["projects"]
    registry = {
        ep["url"]: (project["slug"], ep["platform"])
        for project in projects
        for ep in project["endpoints"]
    }
    async with get_session() as session:
        latest = await session.scalar(
            select(JobExecution)
            .where(
                JobExecution.job_name == "scheduled_health_check",
                JobExecution.status.in_(["completed", "partial"]),
                JobExecution.mode != "journey",
            )
            .order_by(JobExecution.id.desc())
        )
        if not latest:
            return []
        ids = latest.summary.get("final_check_ids", [])
        rows = await session.execute(
            select(Project.slug, DeploymentEndpoint.platform, DeploymentEndpoint.url, HealthCheck)
            .join(HealthCheck, DeploymentEndpoint.id == HealthCheck.endpoint_id)
            .join(Project, Project.id == DeploymentEndpoint.project_id)
            .where(
                HealthCheck.id.in_(ids),
                DeploymentEndpoint.enabled,
                Project.enabled,
                Project.approved,
                DeploymentEndpoint.approved.is_(True),
                DeploymentEndpoint.url.in_(registry),
            )
            .order_by(DeploymentEndpoint.id)
        )
        results = []
        for slug, platform, url, check in rows:
            if registry[url] != (slug, platform):
                continue
            evidence = check.evidence
            results.append(
                {
                    "project": slug,
                    "platform": platform,
                    "state": check.classified_state,
                    "http": check.http_status,
                    "attempts": len(evidence.get("attempts", [])),
                    "cold_start_timeout": evidence.get("reason") == "cold_start_unverified",
                    "browser_checked": "browser" in evidence,
                    "stage_seen": bool(evidence.get("hf_stage")),
                }
            )
        return results


if __name__ == "__main__":
    for row in asyncio.run(last_batch()):
        print(json.dumps(row))
