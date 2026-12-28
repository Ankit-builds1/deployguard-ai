"""Transactional registry changes and evidence-based discovery helpers."""

import re
from urllib.parse import urlsplit

from sqlalchemy import select

from deployguard.database.models import AuditLog, DeploymentEndpoint, ProfileOption, Project
from deployguard.database.session import get_session
from deployguard.registry import normalize, options, profile_lock, snapshot


def clean_link(raw: str) -> str:
    value = raw.strip().rstrip(".,;:`")
    while value.endswith(("**", "~~", "__")):
        value = value[:-2].rstrip(".,;:`")
    return value


def relationship_hints(items):
    groups = {}
    for item in items:
        host = urlsplit(item["url"]).hostname or ""
        label = host.split(".")[0]
        parts = label.split("-")
        backend = any(t in {"api", "backend", "server"} for t in parts)
        item["role_hint"] = "backend" if backend else "web"
        key = "-".join(
            t for t in parts if t not in {"api", "backend", "server", "web", "frontend", "client"}
        )
        keys = []
        if len(key) >= 4:
            keys.append("name:" + key)
        if label == "api":
            keys.append("host:" + host[4:])
        elif not backend:
            keys.append("host:" + host.removeprefix("www."))
        if item.get("repo"):
            keys.append("repo:" + item["repo"].lower())
        for k in keys:
            groups.setdefault(k, []).append(item)
    pairs = {}
    for reason, group in groups.items():
        for a in group:
            for b in group:
                if a["role_hint"] == "web" and b["role_hint"] == "backend":
                    pairs[(a["url"], b["url"])] = {
                        "frontend": a["url"],
                        "backend": b["url"],
                        "evidence": reason,
                    }
                    if len(pairs) >= 100:
                        return list(pairs.values())
    return list(pairs.values())


async def manage(
    action: str,
    urls: list[str] | None = None,
    confirm: bool = False,
    limit: int | None = None,
    repo: str | None = None,
    slug: str | None = None,
    new_url: str | None = None,
) -> dict:
    """Preview by default. Keep existing IDs on repairs and project transfers."""
    with profile_lock():
        async with get_session() as session:
            cfg = await options(session)
            retired = set(cfg["retired"])
            rows = (await session.execute(select(DeploymentEndpoint, Project).join(Project))).all()
            existing = {ep.url: (ep, p) for ep, p in rows}
            if action == "inspect":
                return {
                    **cfg,
                    "approved": sum(ep.approved and ep.url not in retired for ep, p in rows),
                    "items": [
                        {
                            "url": e.url,
                            "slug": p.slug,
                            "repo": p.github_repo,
                            "approved": e.approved and p.approved,
                            "enabled": e.enabled and p.enabled,
                            "suggested_url": clean_link(e.url),
                        }
                        for e, p in rows
                    ],
                }
            changes: list[dict] = []
            if action == "repository":
                project = await session.scalar(select(Project).where(Project.slug == slug))
                if (
                    not project
                    or repo is None
                    or (repo and not re.fullmatch(r"[\w.-]+/[\w.-]+", repo))
                ):
                    raise ValueError(
                        "Provide an existing slug and owner/repository or empty string"
                    )
                changes.append({"slug": slug, "before": project.github_repo, "after": repo or None})
                project.github_repo = repo or None
            elif action == "limit":
                if (
                    limit is None
                    or not 1 <= limit <= 250
                    or limit < sum(ep.approved and ep.url not in retired for ep, p in rows)
                ):
                    raise ValueError("Choose 1–250, covering all approved endpoints")
                changes.append(
                    {
                        "before": cfg["limit"],
                        "after": limit,
                        "used": sum(ep.approved and ep.url not in retired for ep, p in rows),
                    }
                )
                cfg["limit"] = limit
            elif action in {
                "pause",
                "resume",
                "retire",
                "restore",
                "repair",
                "edit",
                "discard_pending",
                "move",
            }:
                if not urls:
                    raise ValueError("Select exact URLs")
                if action == "move" and (
                    not slug
                    or not re.fullmatch("[a-z0-9][a-z0-9-]{0,79}", slug)
                    or (repo and not re.fullmatch(r"[\w.-]+/[\w.-]+", repo))
                ):
                    raise ValueError("Specify a target slug and optional owner/repository")
                if action == "edit" and (len(urls) != 1 or not new_url):
                    raise ValueError("Provide one current URL and a new_url")
                for raw in dict.fromkeys(urls):
                    url = raw if raw in existing else normalize(raw)[0]
                    pair = existing.get(url)
                    if not pair and action == "retire":
                        changes.append({"url": url, "registered": False, "skipped": True})
                        continue
                    if not pair and action not in {"restore"}:
                        raise ValueError("Unknown endpoint")
                    if action == "retire":
                        retired.add(url)
                    if action == "restore":
                        retired.discard(url)
                    if pair:
                        e, p = pair
                        if action in {"pause", "retire"}:
                            e.enabled = False
                        elif action == "resume":
                            if url in retired or not (p.enabled and p.approved and e.approved):
                                raise ValueError("Restore and approve the project before resuming")
                            e.enabled = True
                        elif action == "discard_pending":
                            if e.approved:
                                raise ValueError("Cannot discard an approved endpoint")
                            await session.delete(e)
                        elif action in {"repair", "edit"}:
                            new, platform = normalize(
                                (new_url or "") if action == "edit" else clean_link(url)
                            )
                            if new in existing and new != url:
                                raise ValueError(
                                    "Duplicate target. Review both records before repair"
                                )
                            if url in retired or new in retired:
                                raise ValueError("Restore retired links before repair")
                            if action == "edit" and new != url:
                                # Preserve history against the original address.
                                if not (e.approved and p.approved):
                                    raise ValueError("Edit approved links only")
                                session.add(
                                    DeploymentEndpoint(
                                        project_id=p.id,
                                        url=new,
                                        platform=platform,
                                        enabled=e.enabled,
                                        approved=True,
                                        browser_check_enabled=True,
                                        role=e.role,
                                        expected_status=e.expected_status,
                                    )
                                )
                                retired.add(url)
                                e.enabled = False
                                changes.append({"url": url, "after": new, "retired": url})
                                continue
                            e.url, e.platform = new, platform
                            existing[new] = (e, p)
                        elif action == "move":
                            target = await session.scalar(
                                select(Project).where(Project.slug == slug)
                            )
                            if not target:
                                target = Project(
                                    slug=slug,
                                    name=slug,
                                    github_repo=repo,
                                    approved=p.approved,
                                    enabled=p.enabled,
                                    discovery_source="local",
                                )
                                session.add(target)
                                await session.flush()
                            if repo and target.github_repo and target.github_repo != repo:
                                raise ValueError(
                                    "Target repository conflicts with existing mapping"
                                )
                            if repo:
                                target.github_repo = repo
                            if e.approved and not target.approved:
                                raise ValueError("Choose an approved target project")
                            if not p.enabled:
                                e.enabled = False
                            e.project_id = target.id
                    changes.append({"url": url, "after": pair[0].url if pair else url})
            else:
                raise ValueError("Unknown registry action")
            if (
                action == "restore"
                and sum(ep.approved and ep.url not in retired for ep, p in rows) > cfg["limit"]
            ):
                raise ValueError("Raise the endpoint limit before restoring")
            cfg["retired"] = sorted(retired)
            result = {"action": action, "changes": changes, **cfg}
            if action == "move":
                result.update(target_slug=slug, target_repo=repo)
            if not confirm:
                await session.rollback()
                return {"status": "preview", **result}
            await session.merge(ProfileOption(key="registry", value=cfg))
            session.add(
                AuditLog(
                    actor="operator",
                    action="registry:" + action,
                    target="registry",
                    authorized=True,
                    details=result,
                )
            )
            await session.commit()
            await snapshot(session)
            return {"status": "applied", **result}
