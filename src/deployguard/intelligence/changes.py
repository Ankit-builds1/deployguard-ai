"""Relate incidents to repository changes and rate the risk of a release."""

import asyncio
import re
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import select

from deployguard.config.settings import get_settings
from deployguard.database.models import DeploymentEndpoint, Incident, Project
from deployguard.database.session import get_session
from deployguard.security.redaction import sanitize_untrusted_text

REPO = re.compile(r"^[A-Za-z0-9-]+/[A-Za-z0-9._-]+$")
REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,120}$")
KINDS = [
    ("migration", 25, re.compile(r"(^|/)(migrations?|alembic)/")),
    (
        "dependencies",
        20,
        re.compile(
            r"(^|/)(requirements[^/]*\.txt|pyproject\.toml|uv\.lock|poetry\.lock|package(-lock)?\.json)$"
        ),
    ),
    (
        "configuration",
        15,
        re.compile(
            r"(^|/)(Dockerfile|docker-compose\.yml|vercel\.json|render\.yaml|Procfile|runtime\.txt"
            r"|\.python-version|settings\.py|[^/]*\.config\.(js|ts|mjs))$|^\.streamlit/|^\.github/workflows/"
        ),
    ),
]
TESTS = re.compile(r"(^|/)(tests?/|test_[^/]+\.py$|[^/]+\.(test|spec)\.[jt]sx?$)")
CODE = re.compile(r"\.(py|js|jsx|ts|tsx|html|css|ipynb)$")


class GitHubUnavailable(Exception):
    """The repository could not be read. The message is safe to show."""


async def github(client: httpx.AsyncClient, path: str, **params: Any) -> Any:
    for attempt in range(3):
        try:
            response = await client.get(f"https://api.github.com{path}", params=params)
            break
        except (OSError, httpx.TransportError) as exc:
            if attempt == 2:
                raise GitHubUnavailable(
                    f"GitHub connection failed after 3 attempts ({type(exc).__name__})"
                ) from None
            await asyncio.sleep(0.2 * (attempt + 1))
        except httpx.HTTPError as exc:
            raise GitHubUnavailable(type(exc).__name__) from None
    if response.status_code in {401, 403, 404, 429}:
        raise GitHubUnavailable(
            f"GitHub answered {response.status_code}. The repository may be private or missing, "
            "or the request limit is used up."
        )
    if response.status_code != 200:
        raise GitHubUnavailable(f"GitHub answered {response.status_code}")
    try:
        return response.json()
    except ValueError:
        raise GitHubUnavailable("Invalid JSON response from GitHub") from None


def client() -> httpx.AsyncClient:
    token = get_settings().github_token
    headers = {"Accept": "application/vnd.github+json"}
    if token and "placeholder" not in token:
        headers["Authorization"] = f"Bearer {token}"
    return httpx.AsyncClient(timeout=15.0, headers=headers)


async def _project(slug: str) -> tuple[Project | None, list[Incident]]:
    async with get_session() as session:
        project = await session.scalar(select(Project).where(Project.slug == slug))
        if project is None:
            return None, []
        incidents = (
            await session.scalars(
                select(Incident)
                .join(DeploymentEndpoint)
                .where(
                    DeploymentEndpoint.project_id == project.id,
                    Incident.opened_at >= datetime.now(UTC) - timedelta(days=30),
                    Incident.detected_state.not_in(["SLEEPING", "WAKING"]),
                )
                .order_by(Incident.opened_at)
            )
        ).all()
        return project, list(incidents)


def when(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


async def deployment_changes(slug: str, days: int = 14) -> dict[str, Any]:
    """List recent commits and runs, and which commits came shortly before each incident."""
    project, incidents = await _project(slug)
    if project is None:
        return {"error": f"Project '{slug}' not found"}
    repo = project.github_repo or ""
    if not REPO.match(repo):
        return {"error": "This project has no valid GitHub repository"}
    since = (datetime.now(UTC) - timedelta(days=max(1, min(days, 30)))).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    try:
        async with client() as http:
            commits = await github(http, f"/repos/{repo}/commits", since=since, per_page=50)
            runs = (await github(http, f"/repos/{repo}/actions/runs", per_page=50))["workflow_runs"]
    except GitHubUnavailable as exc:
        return {"project": slug, "repository": repo, "error": str(exc)}
    changes = [
        {
            "sha": c["sha"][:7],
            "at": c["commit"]["committer"]["date"],
            "message": sanitize_untrusted_text(c["commit"]["message"].split("\n")[0], 120),
        }
        for c in commits
    ]
    timeline = []
    for incident in incidents:
        opened = incident.opened_at
        opened = opened if opened.tzinfo else opened.replace(tzinfo=UTC)
        before = [c for c in changes if opened - timedelta(hours=24) <= when(c["at"]) <= opened]
        timeline.append(
            {
                "incident_id": incident.id,
                "state": incident.detected_state,
                "opened_at": opened.isoformat(),
                "commits_in_previous_24h": before,
            }
        )
    passed = next((r for r in runs if r["conclusion"] == "success"), None)
    return {
        "project": slug,
        "repository": repo,
        "commits": changes,
        "failed_runs": [
            {"name": r["name"], "sha": r["head_sha"][:7], "at": r["run_started_at"]}
            for r in runs
            if r["conclusion"] == "failure" and r["run_started_at"] >= since
        ],
        "last_passing_commit": passed["head_sha"][:7] if passed else None,
        "incidents": timeline,
        "note": "Timing alone does not show that a commit caused an incident.",
    }


def rate_release(
    files: list[str], checks: list[str | None], open_incidents: int, recent_incidents: int
) -> dict[str, Any]:
    """Score a set of changed files. Every point has a stated reason."""
    reasons = []
    for name, points, pattern in KINDS:
        hits = [f for f in files if pattern.search(f)]
        if hits:
            reasons.append({"reason": f"{name} changed", "points": points, "files": hits[:5]})
    code = [f for f in files if CODE.search(f) and not TESTS.search(f)]
    if code and not any(TESTS.search(f) for f in files):
        reasons.append({"reason": "code changed without tests", "points": 15, "files": code[:5]})
    if len(files) > 30:
        reasons.append({"reason": f"large change, {len(files)} files", "points": 10})
    if any(c in {"failure", "timed_out", "cancelled"} for c in checks):
        reasons.append({"reason": "a check failed", "points": 50})
    elif not checks:
        reasons.append({"reason": "no automated checks ran", "points": 15})
    elif any(c is None for c in checks):
        reasons.append({"reason": "checks are still running", "points": 10})
    if open_incidents:
        reasons.append({"reason": "the app already has an open incident", "points": 15})
    elif recent_incidents >= 3:
        reasons.append({"reason": f"{recent_incidents} incidents in 30 days", "points": 10})
    score = min(100, sum(int(str(r["points"])) for r in reasons))
    return {
        "risk_level": "high" if score >= 50 else "medium" if score >= 25 else "low",
        "score": score,
        "reasons": reasons,
    }


async def release_risk(slug: str, base: str, head: str) -> dict[str, Any]:
    """Compare two refs before a release. This never deploys or rolls back anything."""
    if not REF.match(base) or not REF.match(head) or ".." in base + head:
        return {"error": "Use plain branch names, tags or commit hashes"}
    project, incidents = await _project(slug)
    if project is None:
        return {"error": f"Project '{slug}' not found"}
    repo = project.github_repo or ""
    if not REPO.match(repo):
        return {"error": "This project has no valid GitHub repository"}
    try:
        async with client() as http:
            diff = await github(http, f"/repos/{repo}/compare/{base}...{head}")
            sha = diff["commits"][-1]["sha"] if diff["commits"] else None
            runs = await github(http, f"/repos/{repo}/commits/{sha}/check-runs") if sha else None
    except GitHubUnavailable as exc:
        return {"project": slug, "repository": repo, "error": str(exc)}
    if not sha:
        return {"project": slug, "repository": repo, "error": "Nothing new between these refs"}
    files = [f["filename"] for f in diff.get("files", [])]
    checks = [r["conclusion"] for r in runs["check_runs"]] if runs else []
    return {
        "project": slug,
        "repository": repo,
        "compared": f"{base}...{head}",
        "commits": diff["total_commits"],
        "files_changed": len(files),
        **rate_release(files, checks, sum(i.status == "open" for i in incidents), len(incidents)),
        "note": "A rule score for review. GitHub returns at most 300 changed files.",
    }
