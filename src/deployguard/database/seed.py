"""Idempotent seeder for platform policies and initial deployment registry."""

from pathlib import Path

import yaml
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from deployguard.database.models import DeploymentEndpoint, PlatformPolicy, Project


async def seed_policies(session: AsyncSession, policies_path: Path) -> int:
    """Load platform policies from YAML into database idempotently."""
    if not policies_path.exists():
        return 0
    data = yaml.safe_load(policies_path.read_text(encoding="utf-8")) or {}
    platforms = data.get("platforms", {})
    count = 0
    for key, cfg in platforms.items():
        existing = await session.scalar(
            select(PlatformPolicy).where(PlatformPolicy.platform == key)
        )
        if existing is None:
            session.add(
                PlatformPolicy(
                    platform=key,
                    display_name=cfg.get("display_name", key),
                    docs_url=cfg.get("docs_url", ""),
                    verified_at=str(cfg.get("verified_at", "")),
                    sleeps_on_inactivity=bool(cfg.get("sleeps_on_inactivity", False)),
                    inactivity_timeout_minutes=cfg.get("inactivity_timeout_minutes"),
                    monthly_free_quota_hours=cfg.get("monthly_free_quota_hours"),
                    min_check_interval_minutes=int(cfg.get("min_check_interval_minutes", 60)),
                    demo_window_interval_minutes=int(cfg.get("demo_window_interval_minutes", 15)),
                    keep_alive_permitted=bool(cfg.get("keep_alive_permitted", False)),
                    supported_recovery_methods=cfg.get("supported_recovery_methods", []),
                    notes=cfg.get("notes", ""),
                )
            )
            count += 1
    await session.commit()
    return count


async def sync_browser_flags(session: AsyncSession, deployments_path: Path) -> int:
    """Apply the registry's browser_check choice to endpoints that are already stored.

    Seeding never edits existing rows, so without this a registry change is ignored in the database.
    """
    data = yaml.safe_load(deployments_path.read_text(encoding="utf-8")) or {}
    wanted = {
        ep["url"]: bool(ep.get("browser_check", False))
        for item in data.get("projects", [])
        for ep in item.get("endpoints", [])
    }
    changed = 0
    for ep in (await session.scalars(select(DeploymentEndpoint))).all():
        flag = wanted.get(ep.url)
        if flag is not None and ep.browser_check_enabled != flag:
            ep.browser_check_enabled = flag
            changed += 1
    await session.commit()
    return changed


async def seed_deployments(session: AsyncSession, deployments_path: Path) -> tuple[int, int]:
    """Load initial projects and deployment endpoints idempotently without duplicating projects."""
    if not deployments_path.exists():
        return (0, 0)
    data = yaml.safe_load(deployments_path.read_text(encoding="utf-8")) or {}
    projects_added = 0
    endpoints_added = 0

    for item in data.get("projects", []):
        slug = item["slug"]
        project = await session.scalar(select(Project).where(Project.slug == slug))
        if project is None:
            project = Project(
                slug=slug,
                name=item["name"],
                github_repo=item.get("github_repo"),
                priority=item.get("priority", "medium"),
                tags=item.get("tags", []),
                enabled=True,
                approved=True,
                discovery_source="initial_registry",
            )
            session.add(project)
            await session.flush()
            projects_added += 1

        for ep in item.get("endpoints", []):
            url = ep["url"]
            existing_ep = await session.scalar(
                select(DeploymentEndpoint).where(DeploymentEndpoint.url == url)
            )
            if existing_ep is None:
                session.add(
                    DeploymentEndpoint(
                        project_id=project.id,
                        url=url,
                        platform=ep.get("platform", "generic"),
                        role=ep.get("role", "primary"),
                        expected_status=int(ep.get("expected_status", 200)),
                        browser_check_enabled=bool(ep.get("browser_check", False)),
                        enabled=True,
                        approved=True,
                    )
                )
                endpoints_added += 1

    await session.commit()
    return (projects_added, endpoints_added)
