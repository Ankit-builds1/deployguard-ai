"""Local snapshots of recorded evidence."""

import csv
import json
from collections import Counter
from datetime import UTC, datetime

from sqlalchemy import select

from deployguard.config.settings import get_settings
from deployguard.database.models import DeploymentEndpoint as Endpoint
from deployguard.database.models import HealthCheck, Project
from deployguard.database.session import get_session
from deployguard.registry import options, stale


async def export(format: str = "markdown") -> dict:
    if format not in {"markdown", "csv", "json", "html"}:
        raise ValueError("Choose markdown, csv, html or json")
    rows = []
    async with get_session() as session:
        retired = (await options(session))["retired"]
        latest = (
            select(HealthCheck.id)
            .where(HealthCheck.endpoint_id == Endpoint.id)
            .order_by(HealthCheck.checked_at.desc(), HealthCheck.id.desc())
            .limit(1)
            .correlate(Endpoint)
            .scalar_subquery()
        )
        query = (
            select(Project, Endpoint, HealthCheck)
            .select_from(Project)
            .join(Endpoint)
            .outerjoin(HealthCheck, HealthCheck.id == latest)
            .order_by(Project.slug, Endpoint.url)
        )
        for p, e, h in (await session.execute(query)).all():
            if e.url in retired:
                state = "RETIRED"
            elif not (e.approved and p.approved):
                state = "PENDING"
            elif not (e.enabled and p.enabled):
                state = "PAUSED"
            elif not h:
                state = "UNCHECKED"
            elif stale(h.checked_at):
                state = "STALE"
            else:
                state = h.classified_state
            from deployguard.insights import score

            points = score(h)
            rows.append(
                dict(
                    project=p.slug,
                    url=e.url,
                    state=state,
                    last_state=h.classified_state if h else "",
                    http=h.http_status if h else "",
                    app_http_status=(h.evidence.get("browser") or {}).get("app_http_status")
                    if h
                    else None,
                    provider_stage=h.evidence.get("hf_stage", "") if h else "",
                    checked_utc=h.checked_at.isoformat() if h else "",
                    browser=(h.evidence.get("browser") or {}).get("marker", "") if h else "",
                )
            )
            if format == "html":
                rows[-1].update(
                    points=str(points["score"]) if points["score"] is not None else "—",
                    coverage=str(points["coverage"]),
                )
    now = datetime.now(UTC)
    root = get_settings().project_root / "reports"
    root.mkdir(parents=True, exist_ok=True)
    path = root / (
        now.strftime("audit-%Y%m%d-%H%M%S-%f.") + ("md" if format == "markdown" else format)
    )
    fields = [
        "project",
        "url",
        "state",
        "last_state",
        "http",
        "app_http_status",
        "provider_stage",
        "checked_utc",
        "browser",
    ]
    with path.open("x", encoding="utf8", newline="") as f:
        if format == "html":
            from deployguard.dashboard import render

            f.write(render(rows, now))
        elif format == "json":
            json.dump(rows, f, indent=2)
        elif format == "csv":
            writer = csv.writer(f)
            writer.writerow(fields)
            for row in rows:
                writer.writerow(
                    [
                        "'" + str(v) if str(v).lstrip().startswith(("=", "+", "-", "@")) else v
                        for v in row.values()
                    ]
                )
        else:
            f.write(
                "# WakeQuill audit · "
                + now.isoformat()
                + "\n\n"
                + " | ".join(fields)
                + "\n"
                + " | ".join(["---"] * len(fields))
                + "\n"
            )
            for row in rows:
                f.write(
                    " | ".join(
                        str(v or "").replace("|", r"\|").replace("<", "&lt;").replace("\n", " ")
                        for v in row.values()
                    )
                    + "\n"
                )
    return {
        "path": str(path),
        "counts": dict(Counter(row["state"] for row in rows)),
        "total": len(rows),
    }
