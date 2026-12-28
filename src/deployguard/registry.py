"""Manage a private SQLite registry. YAML is a generated recovery allowlist."""

import re
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

import yaml
from filelock import AsyncFileLock, FileLock
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from deployguard.config.settings import get_settings
from deployguard.database.models import AuditLog, DeploymentEndpoint, Project
from deployguard.database.seed import seed_policies
from deployguard.database.session import get_session, init_db
from deployguard.monitoring.github_discovery import infer_platform
from deployguard.security.url_validator import validate_public_url


def profile_lock():
    return FileLock(str(get_settings().project_root / "worker.lock"), timeout=0)


def stale(at: datetime | None) -> bool:
    return not at or datetime.now(UTC) - at.replace(tzinfo=UTC) > timedelta(hours=12)


async def initialize():
    root = get_settings().project_root
    from deployguard.intelligence.rag import seed_incident_knowledge

    async with AsyncFileLock(str(root / "init.lock"), timeout=10):
        await init_db()
        async with get_session() as session:
            await seed_policies(session, root / "configs/policies.yaml")
            await seed_incident_knowledge(session)


async def snapshot(session):
    projects = (
        await session.scalars(
            select(Project).where(Project.approved).options(selectinload(Project.endpoints))
        )
    ).all()
    data = {
        "projects": [
            {
                "slug": p.slug,
                "name": p.name,
                "priority": p.priority,
                "endpoints": [
                    {"url": e.url, "platform": e.platform, "browser_check": e.browser_check_enabled}
                    for e in p.endpoints
                    if e.approved and e.enabled
                ],
            }
            for p in projects
        ]
    }
    path = get_settings().project_root / "configs/deployments.yaml"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf8")
    tmp.replace(path)


def normalize(url: str) -> tuple[str, str]:
    url = url.strip()
    if "://" not in url:
        url = "https://" + url
    u = urlsplit(url)
    if (
        u.scheme != "https"
        or u.port not in (None, 443)
        or u.username is not None
        or u.query
        or u.fragment
        or len(url) > 512
        or "*" in url
        or "\\" in url
        or any(c.isspace() for c in url)
    ):
        raise ValueError("Provide a public HTTPS link without credentials, query or fragment.")
    validate_public_url(url, resolve_dns=False)
    host = u.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    url = u._replace(netloc=host, path=u.path or "/").geturl()
    platform = infer_platform(url) or "generic"
    if platform == "huggingface":
        if not re.fullmatch(r"/spaces/[\w.-]+/[\w.-]+/?", u.path):
            raise ValueError("Use a Space URL including owner and Space name")
        url = url.rstrip("/")
    return url, platform


async def options(session) -> dict:
    from deployguard.database.models import ProfileOption

    row = await session.get(ProfileOption, "registry")
    return {"limit": get_settings().max_endpoints, "retired": [], **(row.value if row else {})}


async def register(items: list[dict], *, preview=False) -> dict:
    """Validate and apply a confirmed batch in one transaction."""
    if not items:
        raise ValueError("Provide at least one deployment")
    with profile_lock():
        async with get_session() as session:
            cfg = await options(session)
            aliases = {
                u.rstrip("/"): u for u in await session.scalars(select(DeploymentEndpoint.url))
            }
            saved = []
            seen: dict[str, str] = {}
            skipped: list[dict] = []
            if len(items) > 500:
                raise ValueError("Split imports into batches of 500 or fewer")

            for item in items:
                if not isinstance(item, dict) or not all(
                    isinstance(item.get(k), str) for k in ("slug", "url")
                ):
                    raise ValueError("Each entry requires a slug and URL")
                slug = item["slug"]
                name = item.get("name") or slug
                if (
                    not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,79}", slug)
                    or not isinstance(name, str)
                    or len(name) > 200
                ):
                    raise ValueError(
                        "Use a short lowercase slug containing letters, digits and dashes"
                    )
                url, platform = normalize(item["url"])
                alias = aliases.setdefault(url.rstrip("/"), url)
                if alias != url:
                    skipped.append(
                        {"url": url, "reason": "trailing_slash_variant", "existing": alias}
                    )
                    continue
                if url in cfg["retired"]:
                    skipped.append({"url": url, "reason": "retired"})
                    continue
                if url in seen:
                    if seen[url] != slug:
                        raise ValueError("Conflicting slugs for the same URL")
                    skipped.append({"url": url, "reason": "duplicate"})
                    continue
                seen[url] = slug
                repo = item.get("github_repo", item.get("repo"))
                if repo and not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
                    raise ValueError("Use owner/repository")
                if item.get("platform") not in (None, "generic", "auto", platform):
                    raise ValueError("Platform does not match hostname")
                proj = await session.scalar(select(Project).where(Project.slug == slug))
                if not proj:
                    proj = Project(
                        slug=slug,
                        name=name,
                        github_repo=repo,
                        approved=True,
                        enabled=True,
                        priority="medium",
                        tags=[platform],
                        discovery_source="local",
                    )
                    session.add(proj)
                    await session.flush()
                elif not proj.approved:
                    proj.approved = proj.enabled = True
                ep = await session.scalar(
                    select(DeploymentEndpoint).where(DeploymentEndpoint.url == url)
                )
                if ep and ep.project_id != proj.id:
                    raise ValueError("Link already registered under another project")
                ignored = []
                if item.get("name") and proj.name != name:
                    ignored.append("name")
                if repo and proj.github_repo != repo:
                    ignored.append("github_repo")
                if ep and ep.approved:
                    skipped.append(
                        {
                            "url": url,
                            "ignored_fields": ignored,
                            "reason": "existing" if ep.enabled and proj.enabled else "paused",
                        }
                    )
                    continue
                if not ep:
                    ep = DeploymentEndpoint(project_id=proj.id, url=url, platform=platform)
                    session.add(ep)
                ep.platform = platform
                ep.enabled = ep.approved = True
                ep.browser_check_enabled = True
                await session.flush()
                saved.append(
                    {
                        "slug": slug,
                        "url": url,
                        "platform": platform,
                        **({"ignored_fields": ignored} if ignored else {}),
                    }
                )
            count = await session.scalar(
                select(func.count())
                .select_from(DeploymentEndpoint)
                .where(DeploymentEndpoint.approved, DeploymentEndpoint.url.not_in(cfg["retired"]))
            )
            report = {
                "items": saved,
                "skipped": skipped,
                "limit": cfg["limit"],
                "total_after": count,
            }
            if preview:
                await session.rollback()
                return {"status": "preview", "fits": (count or 0) <= cfg["limit"], **report}
            if (count or 0) > cfg["limit"]:
                raise ValueError(f"Import needs {count} slots. Current limit is {cfg['limit']}.")
            session.add(
                AuditLog(
                    actor="operator",
                    action="register",
                    target="registry",
                    authorized=True,
                    details={"count": len(saved)},
                )
            )
            await session.commit()
            await snapshot(session)
            return {"status": "registered", **report}


async def modify(slug: str, *, priority=None, enabled=None, name=None, remove=False) -> dict:
    with profile_lock():
        async with get_session() as session:
            proj = await session.scalar(select(Project).where(Project.slug == slug))
            if proj is None:
                return {"error": "Unknown project"}
            if priority is not None:
                if priority not in {"low", "medium", "high"}:
                    return {"error": "Choose low, medium or high"}
                proj.priority = priority
            if enabled is not None:
                proj.enabled = enabled
            if name is not None:
                if not name.strip() or not isinstance(name, str) or len(name) > 200:
                    return {"error": "Provide a project name up to 200 characters"}
                proj.name = name
            if remove:
                await session.delete(proj)
            action = "removed" if remove else "updated"
            session.add(
                AuditLog(actor="operator", action=action, target=slug, authorized=True, details={})
            )
            await session.commit()
            await snapshot(session)
            return {
                "status": action,
                "slug": slug,
                "enabled": proj.enabled,
                "priority": proj.priority,
            }
