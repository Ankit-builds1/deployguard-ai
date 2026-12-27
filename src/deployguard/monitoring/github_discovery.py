"""GitHub repository deployment discovery with strict URL filtering and approval gating."""

import logging
import re
from dataclasses import dataclass
from urllib.parse import urlparse

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from deployguard.config.settings import get_settings
from deployguard.database.models import DeploymentEndpoint, Project
from deployguard.security.redaction import sanitize_untrusted_text

_URL_PATTERN = re.compile(r"https?://[^\s\)\]>\"']+")

# Only auto-candidate hosting platforms; excludes docs, datasets, social, etc.
_HOSTING_PLATFORM_PATTERNS: list[tuple[str, str]] = [
    (".onrender.com", "render"),
    (".streamlit.app", "streamlit"),
    ("huggingface.co/spaces/", "huggingface"),
    (".vercel.app", "vercel"),
    (".github.io", "github_pages"),
]

_IGNORED_DOMAINS = {
    "github.com",
    "docs.github.com",
    "shields.io",
    "img.shields.io",
    "linkedin.com",
    "twitter.com",
    "x.com",
    "youtube.com",
    "kaggle.com",
    "arxiv.org",
    "pypi.org",
    "npmjs.com",
}


def infer_platform(url: str) -> str | None:
    """Infer hosting platform if the URL matches a supported deployment host."""
    lower = url.lower()
    parsed = urlparse(lower)
    host = parsed.hostname or ""
    if any(d in host for d in _IGNORED_DOMAINS):
        return None
    if host == "huggingface.co" and parsed.path.startswith("/spaces/"):
        return "huggingface"
    for marker, platform in _HOSTING_PLATFORM_PATTERNS:
        if host.endswith(marker):
            return platform
    return None


@dataclass
class DiscoveredEndpoint:
    repo_full_name: str
    repo_name: str
    url: str
    platform: str
    source: str
    already_registered: bool


async def discover_from_github(
    session: AsyncSession,
    username: str | None = None,
    register_pending: bool = True,
) -> list[DiscoveredEndpoint]:
    """Scan a GitHub user's public repositories for deployment URLs.

    Newly discovered endpoints are stored with approved=False and enabled=False
    so active monitoring requires explicit user approval.
    """
    settings = get_settings()
    target_user = username or settings.github_username
    if not re.fullmatch(r"[a-zA-Z0-9-]{1,39}", target_user):
        raise ValueError("Provide a GitHub username")
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "DeployGuard-AI/0.1"}
    if settings.github_token and "placeholder" not in settings.github_token:
        headers["Authorization"] = f"Bearer {settings.github_token}"

    discovered: list[DiscoveredEndpoint] = []
    seen_urls: set[str] = set()

    async with httpx.AsyncClient(timeout=15.0, headers=headers) as client:
        resp = await client.get(
            f"https://api.github.com/users/{target_user}/repos",
            params={"per_page": 100, "sort": "updated"},
        )
        resp.raise_for_status()
        repos = resp.json()

        for repo in repos:
            full_name = repo.get("full_name", "")
            repo_name = repo.get("name", "")
            candidates: list[tuple[str, str]] = []

            homepage = (repo.get("homepage") or "").strip()
            if homepage.startswith(("http://", "https://")):
                candidates.append((homepage, "homepage"))

            if repo.get("has_pages"):
                pages_url = f"https://{target_user.lower()}.github.io/{repo_name}/"
                if repo_name.lower() == f"{target_user.lower()}.github.io":
                    pages_url = f"https://{target_user.lower()}.github.io/"
                candidates.append((pages_url, "github_pages"))

            # Fetch README for deployment links
            try:
                readme_resp = await client.get(
                    f"https://api.github.com/repos/{full_name}/readme",
                    headers={**headers, "Accept": "application/vnd.github.raw+json"},
                )
                if readme_resp.status_code == 200:
                    safe_readme = sanitize_untrusted_text(readme_resp.text, max_length=15000)
                    for match in _URL_PATTERN.findall(safe_readme):
                        candidates.append((match.rstrip(".,;:"), "readme"))
            except Exception:
                logging.getLogger(__name__).warning("README retrieval skipped")

            for raw_url, source in candidates:
                platform = infer_platform(raw_url)
                if platform is None:
                    continue
                from deployguard.registry import normalize

                try:
                    normalized, _ = normalize(raw_url)
                except ValueError:
                    continue
                raw_url = normalized
                if normalized in seen_urls:
                    continue
                seen_urls.add(normalized)

                existing_ep = await session.scalar(
                    select(DeploymentEndpoint).where(
                        DeploymentEndpoint.url.in_([raw_url, normalized])
                    )
                )
                already = existing_ep is not None
                discovered.append(
                    DiscoveredEndpoint(
                        repo_full_name=full_name,
                        repo_name=repo_name,
                        url=raw_url,
                        platform=platform,
                        source=source,
                        already_registered=already,
                    )
                )

                if register_pending and not already:
                    slug = re.sub("[^a-z0-9-]+", "-", repo_name.lower()).strip("-")[:80]
                    if not slug:
                        continue
                    project = await session.scalar(select(Project).where(Project.slug == slug))
                    if project is None:
                        project = Project(
                            slug=slug,
                            name=repo_name.replace("-", " ").title(),
                            github_repo=full_name,
                            priority="medium",
                            tags=[platform, "discovered"],
                            enabled=False,
                            approved=False,
                            discovery_source="github_discovery",
                        )
                        session.add(project)
                        await session.flush()

                    session.add(
                        DeploymentEndpoint(
                            project_id=project.id,
                            url=raw_url,
                            platform=platform,
                            role=f"discovered-{source}",
                            expected_status=200,
                            browser_check_enabled=False,
                            enabled=False,
                            approved=False,
                        )
                    )

        if register_pending:
            await session.commit()

    return discovered
