"""Compare profile settings with the local database. Secrets are reported by name only."""

import hashlib
import json
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import desc, inspect, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from deployguard.config.settings import get_settings
from deployguard.database.models import AuditLog, PlatformPolicy, Project
from deployguard.database.session import get_session


def finding(check: str, status: str, detail: str, fix: str = "") -> dict[str, str]:
    return {"check": check, "status": status, "detail": detail, **({"fix": fix} if fix else {})}


def check_files(root: Path) -> list[dict[str, str]]:
    missing = [
        name
        for name in ("policies", "deployments", "journeys", "dependencies")
        if not (root / "configs" / f"{name}.yaml").is_file()
    ]
    return [
        finding(
            "local_config", "warning" if missing else "ok", f"Missing files: {missing or 'none'}"
        )
    ]


async def check_database(session: AsyncSession, root: Path) -> list[dict[str, str]]:
    results = []
    registry = yaml.safe_load((root / "configs/deployments.yaml").read_text(encoding="utf8"))
    wanted = {
        e["url"]: (p["slug"], e["platform"], bool(e.get("browser_check", False)))
        for p in registry["projects"]
        for e in p["endpoints"]
    }
    projects = (
        await session.scalars(select(Project).options(selectinload(Project.endpoints)))
    ).all()
    stored = {
        ep.url: (p.slug, ep.platform, ep.browser_check_enabled)
        for p in projects
        for ep in p.endpoints
        if p.approved and ep.approved and ep.enabled
    }
    missing = sorted(set(wanted) - set(stored))
    extra = sorted(set(stored) - set(wanted))
    changed = sorted(url for url in set(wanted) & set(stored) if wanted[url] != stored[url])
    drifted = bool(missing or extra or changed)
    results.append(
        finding(
            "registry",
            "warning" if drifted else "ok",
            f"{len(wanted)} registered. Not in the database: {missing or 'none'}. "
            f"Only in the database: {extra or 'none'}. Different: {changed or 'none'}.",
            "Review approved links and re-register them to refresh the recovery allowlist."
            if drifted
            else "",
        )
    )

    policies = yaml.safe_load((root / "configs/policies.yaml").read_text(encoding="utf8"))
    fields = ("min_check_interval_minutes", "supported_recovery_methods", "keep_alive_permitted")
    rows = {p.platform: p for p in (await session.scalars(select(PlatformPolicy))).all()}
    different = [
        f"{name}.{field}"
        for name, item in policies["platforms"].items()
        for field in fields
        if name not in rows or getattr(rows[name], field) != item[field]
    ]
    results.append(
        finding(
            "platform_policies",
            "warning" if different else "ok",
            f"Different from policies.yaml: {different or 'none'}.",
            "Seeding never updates stored policies. Review and update these rows by hand."
            if different
            else "",
        )
    )

    revisions = {"b3c08d532a11"}
    connection = await session.connection()
    tracked = await connection.run_sync(lambda c: inspect(c).has_table("alembic_version"))
    current = (
        await session.scalar(text("SELECT version_num FROM alembic_version")) if tracked else None
    )
    results.append(
        finding(
            "database_migration",
            "ok" if current in revisions else "warning",
            f"Database revision: {current or 'not tracked by Alembic'}.",
            ""
            if current in revisions
            else "Fine for a throwaway SQLite file. Use alembic upgrade head on a shared one.",
        )
    )
    return results


def credential_presence() -> dict[str, bool]:
    settings = get_settings()
    names = {
        "TELEGRAM_BOT_TOKEN": settings.telegram_bot_token,
        "TELEGRAM_CHAT_ID": settings.telegram_chat_id,
        "NVIDIA_NIM_API_KEY": settings.nvidia_nim_api_key,
        "GROQ_API_KEY": settings.groq_api_key,
        "GEMINI_API_KEY": settings.gemini_api_key,
    }
    return {name: bool(v and "placeholder" not in v) for name, v in names.items()}


async def check_drift() -> dict[str, Any]:
    """Run every comparison and keep a snapshot when the result changes."""
    root = get_settings().project_root
    findings = check_files(root)
    async with get_session() as session:
        findings += await check_database(session, root)
        digest = hashlib.sha256(json.dumps(findings, sort_keys=True).encode()).hexdigest()[:16]
        last = await session.scalar(
            select(AuditLog)
            .where(AuditLog.action == "configuration:snapshot")
            .order_by(desc(AuditLog.id))
            .limit(1)
        )
        changed = last is None or last.details.get("digest") != digest
        if changed:
            session.add(
                AuditLog(
                    actor="drift_check",
                    action="configuration:snapshot",
                    target="deployguard",
                    details={"digest": digest, "findings": findings},
                )
            )
            await session.commit()
    return {
        "warnings": sum(f["status"] == "warning" for f in findings),
        "findings": findings,
        "credentials_present_here": credential_presence(),
        "changed_since_last_check": changed,
        "scope": "Local profile, registry and SQLite database.",
    }
