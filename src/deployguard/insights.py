"""Local health evidence and privacy-preserving diagnostic reports."""

import json
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select

from deployguard import __version__
from deployguard.config.settings import get_settings
from deployguard.database.models import DeploymentEndpoint as Endpoint
from deployguard.database.models import (
    HealthCheck,
    Incident,
    Project,
    RecoveryAttempt,
)
from deployguard.database.session import get_session
from deployguard.registry import stale
from deployguard.scheduler.lease import usage


def score(check):
    if (
        not check
        or stale(check.checked_at)
        or check.classified_state in {"UNKNOWN", "WAKING", "RATE_LIMITED"}
    ):
        return {"score": None, "coverage": 0, "reason": "No recent conclusive check"}
    browser = check.evidence.get("browser") or {}
    passed = {}
    if check.http_status is not None:
        passed["http"] = 200 <= check.http_status < 400
    if check.tls_valid is not None:
        passed["tls"] = check.tls_valid
    if check.total_response_ms is not None:
        passed["under_3_seconds"] = check.total_response_ms <= 3000
    marker = browser.get("marker")
    if marker not in (None, "browser_unverified", "asset_load_failed", "network_unverified"):
        rendered = browser.get("rendered_ok")
        if rendered is None:
            rendered = marker in ("page_rendered", "visible_widget")
        passed["rendered"] = rendered
        if (
            rendered
            or browser.get("page_errors")
            or browser.get("api_errors")
            or marker in ("runtime_error", "error_page")
        ):
            passed["runtime"] = not (
                browser.get("page_errors")
                or browser.get("api_errors")
                or marker in ("runtime_error", "error_page")
            )
    passed["available"] = check.classified_state == "HEALTHY"
    unavailable = check.classified_state in {"DOWN", "SLEEPING", "AUTH_REQUIRED", "QUOTA_EXHAUSTED"}
    return {
        "score": 0 if unavailable else round(100 * sum(passed.values()) / 6),
        "availability_blocked": unavailable,
        "coverage": round(100 * len(passed) / 6),
        "criteria": passed,
        "functional_verification": "not scored",
    }


async def profile_scores() -> list[dict]:
    async with get_session() as s:
        latest = (
            select(HealthCheck.id)
            .where(HealthCheck.endpoint_id == Endpoint.id)
            .order_by(HealthCheck.checked_at.desc(), HealthCheck.id.desc())
            .limit(1)
            .correlate(Endpoint)
            .scalar_subquery()
        )
        stmt = (
            select(Project.slug, Endpoint, HealthCheck)
            .select_from(Project)
            .join(Endpoint)
            .outerjoin(HealthCheck, HealthCheck.id == latest)
            .where(Project.enabled, Project.approved, Endpoint.enabled, Endpoint.approved)
        )
        rows = [
            {
                "slug": slug,
                "url": ep.url,
                "last_state": h.classified_state if h else None,
                **score(h),
            }
            for slug, ep, h in await s.execute(stmt)
        ]
    return sorted(rows, key=lambda r: r["score"] if r["score"] is not None else -1, reverse=True)


async def timeline(slug: str, limit: int) -> list[dict]:
    events = []
    limit = max(1, min(200, limit))
    async with get_session() as s:
        endpoints = dict(
            (
                await s.execute(
                    select(Endpoint.id, Endpoint.url).join(Project).where(Project.slug == slug)
                )
            ).all()
        )
        if not endpoints:
            raise ValueError("Unknown or empty project")
        from typing import Any

        sources: list[tuple[Any, Any, Any, str]] = [
            (HealthCheck, HealthCheck.checked_at, HealthCheck.classified_state, "check"),
            (Incident, Incident.opened_at, Incident.detected_state, "incident"),
            (Incident, Incident.resolved_at, Incident.detected_state, "resolved"),
            (RecoveryAttempt, RecoveryAttempt.executed_at, RecoveryAttempt.outcome, "recovery"),
        ]
        for model, date, field, kind in sources:
            stmt = (
                select(model.endpoint_id, date, field)
                .where(model.endpoint_id.in_(endpoints), date.is_not(None))
                .order_by(date.desc(), model.id.desc())
                .limit(limit)
            )
            for eid, at, value in await s.execute(stmt):
                events.append(
                    dict(
                        url=endpoints[eid],
                        at=at.replace(tzinfo=UTC).isoformat(),
                        event=kind,
                        value=value,
                    )
                )
    return sorted(events, key=lambda e: e["at"], reverse=True)[:limit]


async def bug_report(check_id: int, expected: str, confirm: bool) -> dict:
    if expected not in {"HEALTHY", "DOWN", "DEGRADED", "SLEEPING", "UNKNOWN"}:
        raise ValueError("Choose an expected health state")
    async with get_session() as s:
        h = await s.get(HealthCheck, check_id)
        if not h:
            raise ValueError("Unknown check")
        ep = await s.get(Endpoint, h.endpoint_id)
        if not ep:
            raise ValueError("Unknown endpoint")
        browser = h.evidence.get("browser") or {}
        report = dict(
            version=__version__,
            platform=ep.platform,
            expected=expected,
            actual=h.classified_state,
            http_status=h.http_status,
            checked_utc=h.checked_at.isoformat(),
            marker=browser.get("marker"),
            page_errors=browser.get("page_errors"),
            api_errors=browser.get("api_errors"),
            category="user-reported discrepancy",
            steps=[
                "Register a comparable public test app",
                "Run check_project_health",
                "Compare browser evidence with the observed state",
            ],
        )
    if not confirm:
        return {"status": "preview", "report": report}
    path = (
        get_settings().project_root
        / "reports"
        / datetime.now(UTC).strftime("bug-%Y%m%d-%H%M%S-%f.json")
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf8") as out:
        json.dump(report, out, indent=2)
    return {"status": "saved", "path": str(path), "report": report}


async def doctor() -> dict:
    from playwright.async_api import async_playwright

    from deployguard.browser.runner import in_browser_loop
    from deployguard.monitoring.inventory import HOSTS

    cfg = get_settings()

    async def probe():
        async with async_playwright() as pw:
            browser = await pw.chromium.launch()
            await browser.close()

    try:
        await in_browser_loop(probe, 25)
        chromium = "ready"
    except Exception as exc:
        chromium = (
            f"{type(exc).__name__}. Run wakequill install-browser and check system libraries."
        )
    bundled = Path(__file__).parent / "skill/SKILL.md"
    if not bundled.exists():
        bundled = Path(__file__).resolve().parents[2] / "skills/wakequill/SKILL.md"
    skills = {}
    for client in (".agents", ".claude"):
        path = Path.home() / client / "skills/wakequill/SKILL.md"
        skills[client] = (
            "missing"
            if not path.exists()
            else "matches"
            if path.read_text(encoding="utf8") == bundled.read_text(encoding="utf8")
            else "different"
        )
    return dict(
        version=__version__,
        database="connected",
        watcher_recent=(await usage())["watcher_recent"],
        chromium=chromium,
        skills=skills,
        tokens_present={name: bool(getattr(cfg, name + "_token")) for name in HOSTS},
        dry_run=cfg.dry_run,
        kill_switch=cfg.kill_switch,
    )
