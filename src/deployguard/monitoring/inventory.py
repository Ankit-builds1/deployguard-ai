"""Read account inventories from fixed provider APIs. Never visit discovered URLs."""

import asyncio
import re
from urllib.parse import urlsplit

import httpx
from sqlalchemy import select

from deployguard.config.settings import get_settings
from deployguard.database.models import DeploymentEndpoint, Project
from deployguard.database.session import get_session
from deployguard.management import clean_link, relationship_hints
from deployguard.monitoring.github_discovery import infer_platform
from deployguard.registry import normalize, options

HOSTS = {
    "github": "api.github.com",
    "vercel": "api.vercel.com",
    "netlify": "api.netlify.com",
    "render": "api.render.com",
    "cloudflare": "api.cloudflare.com",
    "huggingface": "huggingface.co",
}
REPO = re.compile(r"[a-zA-Z0-9-]+/[\w.-]+")
LINK = re.compile(r'https://[^\s<>"\x27)\]]+')
MAX_REQUESTS = 500


class StopInventory(Exception):
    pass


class Inventory:
    def __init__(self, provider, token, items, errors):
        self.provider = provider
        self.token = token
        self.items = items
        self.errors = errors
        self.requests = 0
        self.repositories = 0
        self.progress: dict = {}

    def issue(self, reason, scope="account"):
        self.errors.append({"provider": self.provider, "scope": scope, "reason": reason})

    async def read(self, client, path, params=None, *, scope="account", raw=False, optional=False):
        if self.requests >= MAX_REQUESTS:
            raise StopInventory("request limit reached")
        headers = {"Accept": "application/vnd.github.raw+json" if raw else "application/json"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        for attempt in range(3):
            try:
                if self.requests >= MAX_REQUESTS:
                    raise StopInventory("request limit reached")
                self.requests += 1
                r = await client.get(
                    "https://" + HOSTS[self.provider] + path,
                    params=params,
                    headers=headers,
                    follow_redirects=False,
                )
                break
            except (OSError, httpx.TransportError):
                if attempt == 2:
                    raise

                await asyncio.sleep(0.25 * (attempt + 1))
        if self.provider == "github":
            for name in ("remaining", "reset"):
                if value := r.headers.get("x-ratelimit-" + name):
                    self.progress[name] = value
            if not r.is_success and (r.status_code == 429 or self.progress.get("remaining") == "0"):
                raise StopInventory(
                    "GitHub quota exhausted. Resume after reset or configure GITHUB_TOKEN."
                )
        if optional and r.status_code == 404:
            return None
        if (
            r.status_code in (401, 429)
            or r.headers.get("x-ratelimit-remaining") == "0"
            and not r.is_success
        ):
            raise StopInventory(f"HTTP {r.status_code} - check access and rate limits")
        if not r.is_success:
            if scope == "account":
                raise StopInventory(f"HTTP {r.status_code}")
            self.issue(f"HTTP {r.status_code}", scope)
            return None
        return r

    def add(self, url, source, repo=None):
        if not isinstance(url, str) or not url:
            return
        try:
            link, platform = normalize(clean_link(url) if source == "readme" else url)
        except ValueError:
            return
        host = urlsplit(link).hostname or ""
        if source == "readme" and urlsplit(link).path.lower().endswith(
            (".pdf", ".zip", ".png", ".jpg", ".svg")
        ):
            return
        if "." not in host or host.endswith((".local", ".internal", ".localhost")):
            return
        if any(
            host == d or host.endswith("." + d)
            for d in (
                "github.com",
                "githubusercontent.com",
                "shields.io",
                "pypi.org",
                "linkedin.com",
                "youtube.com",
            )
        ):
            return
        if source == "readme" and not (
            infer_platform(link)
            or host.endswith(
                (
                    ".netlify.app",
                    ".pages.dev",
                    ".up.railway.app",
                    ".web.app",
                    ".firebaseapp.com",
                    ".fly.dev",
                )
            )
        ):
            return
        if source == "readme" and (host.startswith("deploy-preview-") or "-git-" in host):
            return
        key = f"{self.provider}:{source}"
        item = self.items.setdefault(
            link, {"url": link, "platform": platform, "source": key, "sources": [], "repo": None}
        )
        if platform == "vercel" and re.search(r"-[a-z0-9]{9}-[a-z0-9-]+\.vercel\.app$", host):
            item["possible_build_url"] = True
        item["occurrences"] = item.get("occurrences", 0) + 1
        mentions = item.setdefault("mentions", [])
        evidence = item.setdefault("repo_evidence", {})
        if repo and REPO.fullmatch(repo):
            if source == "readme":
                if repo not in mentions:
                    mentions.append(repo)
            else:
                rank = {
                    "deployment": 4,
                    "pages": 4,
                    "production": 3,
                    "service": 3,
                    "homepage": 2,
                }.get(source, 1)
                evidence[repo] = max(rank, evidence.get(repo, 0))
                best = [r for r, v in evidence.items() if v == max(evidence.values())]
                item["repo"] = best[0] if len(best) == 1 else None
        if key not in item["sources"]:
            item["sources"].append(key)

    async def github(self, client, username, private, offset=0):
        if private and not self.token:
            raise StopInventory("Private discovery requires GITHUB_TOKEN")
        if not username and not self.token:
            raise StopInventory("Provide a GitHub username or GITHUB_TOKEN")
        if username and not re.fullmatch(r"[A-Za-z0-9-]{1,39}", username):
            raise StopInventory("Invalid GitHub username")
        authenticated = private or not username
        path = "/user/repos" if authenticated else f"/users/{username}/repos"
        opts = (
            {
                "visibility": "all" if private else "public",
                "affiliation": "owner,organization_member,collaborator",
            }
            if authenticated
            else {"type": "owner"}
        )
        page = offset // 100 + 1
        self.progress.update(resume_offset=offset, listed=0)
        opts.update(sort="full_name", direction="asc")
        while True:
            r = await self.read(client, path, {**opts, "per_page": 100, "page": page})
            rows = r.json()
            self.progress["listed"] += len(rows)
            for row in rows:
                name = row["full_name"]
                if (
                    REPO.fullmatch(name)
                    and (private or not row.get("private"))
                    and (not username or name.split("/")[0].lower() == username.lower())
                ):
                    self.add(row.get("homepage"), "homepage", name)
            for index, row in enumerate(rows, start=(page - 1) * 100):
                if index < offset:
                    continue
                self.progress["resume_offset"] = index
                repo = row["full_name"]
                if not REPO.fullmatch(repo) or (row.get("private") and not private):
                    continue
                if username and repo.split("/")[0].lower() != username.lower():
                    continue

                base = "/repos/" + repo
                if row.get("has_pages") is True:
                    pages = await self.read(client, base + "/pages", scope=repo)
                    if pages:
                        self.add(pages.json().get("html_url"), "pages", repo)
                    else:
                        owner, name = repo.split("/")
                        suffix = "" if name.lower() == owner.lower() + ".github.io" else name + "/"
                        self.add(f"https://{owner}.github.io/" + suffix, "pages_hint", repo)
                readme = await self.read(
                    client, base + "/readme", scope=repo, raw=True, optional=True
                )
                if readme:
                    for match in LINK.findall(readme.text[:250000]):
                        self.add(match.rstrip(".,;:"), "readme", repo)
                deployments = await self.read(
                    client, base + "/deployments", {"per_page": 30}, scope=repo
                )
                if deployments:
                    seen = set()
                    checked: dict[str, int] = {}
                    for d in deployments.json():
                        env = str(d.get("environment", "")).lower()
                        if (
                            env in seen
                            or d.get("transient_environment")
                            or not (
                                d.get("production_environment")
                                or env in {"production", "prod", "github-pages"}
                            )
                        ):
                            continue
                        # A failed deployment can leave the previous production URL active.
                        checked[env] = checked.get(env, 0) + 1
                        status = await self.read(
                            client,
                            base + f"/deployments/{int(d['id'])}/statuses",
                            {"per_page": 1},
                            scope=repo,
                        )
                        if (
                            status
                            and (events := status.json())
                            and events[0].get("state") == "success"
                        ):
                            candidate = events[0].get("environment_url")
                            try:
                                key = (
                                    normalize(candidate)[0] if isinstance(candidate, str) else None
                                )
                            except ValueError:
                                continue
                            self.add(candidate, "deployment", repo)
                            if key and key in self.items:
                                seen.add(env)
                                if checked[env] > 1:
                                    self.items[key]["previous_success"] = {
                                        "environment": env,
                                        "created_at": events[0].get("created_at"),
                                        "review_required": True,
                                    }
                self.repositories += 1
                self.progress["resume_offset"] = index + 1
            if "next" not in r.links and len(rows) < 100:
                self.progress["resume_offset"] = None
                break
            page += 1

    async def hosting(self, client):
        cfg = get_settings()
        if not self.token:
            raise StopInventory(f"Set {self.provider.upper()}_TOKEN in the local profile")
        provider = self.provider
        params: dict = {}
        if provider == "huggingface":
            identity = await self.read(client, "/api/whoami-v2")
            params = {"author": identity.json()["name"], "limit": 100}
        if provider == "cloudflare" and not re.fullmatch(
            "[A-Za-z0-9_-]+", cfg.cloudflare_account_id
        ):
            raise StopInventory("Set CLOUDFLARE_ACCOUNT_ID")
        paths = {
            "vercel": "/v9/projects",
            "render": "/v1/services",
            "netlify": "/api/v1/sites",
            "cloudflare": f"/client/v4/accounts/{cfg.cloudflare_account_id}/pages/projects",
            "huggingface": "/api/spaces",
        }
        page = 1
        while True:
            if provider == "vercel":
                params["limit"] = 100
                if cfg.vercel_team_id:
                    params["teamId"] = cfg.vercel_team_id
            elif provider == "render":
                params["limit"] = 100
            elif provider in ("netlify", "cloudflare"):
                params = {"per_page": 50, "page": page}
            resp = await self.read(client, paths[provider], params)
            data = resp.json()
            if provider == "vercel":
                for project in data["projects"]:
                    target = (project.get("targets") or {}).get("production") or {}
                    for alias in target.get("alias") or []:
                        binding = project.get("link") or {}
                        repo = (
                            f"{binding.get('org', '')}/{binding.get('repo', '')}"
                            if binding.get("type") == "github"
                            else None
                        )
                        self.add(alias, "production", repo)
                nxt = data["pagination"].get("next")
                if not nxt:
                    break
                if params.get("until") == nxt:
                    raise StopInventory("Repeated pagination cursor")
                params["until"] = nxt
            elif provider == "render":
                for entry in data:
                    svc = entry["service"]
                    origin = svc.get("repo") or ""
                    repo = (
                        origin.removeprefix("https://github.com/").removesuffix(".git")
                        if origin.startswith("https://github.com/")
                        else None
                    )
                    self.add((svc.get("serviceDetails") or {}).get("url"), "service", repo)
                if not data or len(data) < 100 and not data[-1].get("cursor"):
                    break
                cursor = data[-1].get("cursor")
                if not cursor or cursor == params.get("cursor"):
                    raise StopInventory("Missing or repeated cursor")
                params["cursor"] = cursor
            elif provider == "netlify":
                for site in data:
                    self.add(site.get("ssl_url") or site.get("custom_domain"), "site")
                if len(data) < 50 and "next" not in resp.links:
                    break
            elif provider == "cloudflare":
                for project in data["result"]:
                    for domain in project.get("domains") or [project.get("subdomain")]:
                        self.add(domain, "pages")
                if page >= data["result_info"]["total_pages"]:
                    break
            else:
                for space in data:
                    if not space.get("private"):
                        self.add("https://huggingface.co/spaces/" + space["id"], "space")
                if "next" not in resp.links:
                    break
                # Only consume a cursor. Never send credentials to a supplied next URL.
                cursor = httpx.URL(resp.links["next"]["url"]).params.get("cursor")
                if not cursor or cursor == params.get("cursor"):
                    raise StopInventory("Missing or repeated cursor")
                params["cursor"] = cursor
            page += 1


def group_pages(items: dict, existing: set[str]) -> None:
    """Only collapse subordinate README links. Keep provider and registered routes."""
    groups: dict = {}
    for url in items:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        if host == "huggingface.co":
            continue
        segment = parsed.path.strip("/").split("/")[0] if host.endswith(".github.io") else ""
        groups.setdefault((host, segment), []).append(url)
    for urls in groups.values():
        primary = min(
            urls,
            key=lambda u: (
                u not in existing,
                items[u]["sources"] == ["github:readme"],
                len(urlsplit(u).path),
                u,
            ),
        )
        for url in urls:
            if url == primary or url in existing or items[url]["sources"] != ["github:readme"]:
                continue
            parent = items[primary]
            child = items.pop(url)
            parent.setdefault("paths", []).append(urlsplit(url).path)
            parent["mentions"] = sorted(set(parent["mentions"] + child["mentions"]))
            parent["occurrences"] += child["occurrences"]


async def discover(
    providers: list[str] | None = None,
    username: str | None = None,
    include_private: bool = False,
    github_offset: int = 0,
) -> dict:
    if github_offset < 0:
        raise ValueError("Use a nonnegative github_offset")
    cfg = get_settings()
    if cfg.kill_switch:
        return {"status": "skipped", "reason": "kill_switch_enabled", "items": []}
    selected = list(dict.fromkeys(providers or ["github"]))
    if any(p not in HOSTS for p in selected):
        raise ValueError("Choose from " + ", ".join(HOSTS))
    items: dict = {}
    errors: list = []
    stats = {}
    for provider in selected:
        inv = Inventory(provider, getattr(cfg, provider + "_token"), items, errors)
        try:
            async with (
                asyncio.timeout(180),
                httpx.AsyncClient(timeout=15, trust_env=False) as client,
            ):
                if provider == "github":
                    await inv.github(
                        client,
                        username or (None if include_private else cfg.github_username),
                        include_private,
                        github_offset,
                    )
                else:
                    await inv.hosting(client)
        except StopInventory as exc:
            inv.issue(str(exc))
        except (
            httpx.HTTPError,
            OSError,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
        ) as exc:
            inv.issue(type(exc).__name__)
        stats[provider] = {
            "requests": inv.requests,
            "repositories": inv.repositories,
            **inv.progress,
        }
    async with get_session() as session:
        cfg_options = await options(session)
        retired = set(cfg_options["retired"])
        excluded = retired.intersection(items)
        for url in excluded:
            del items[url]
        existing = {
            ep.url: (p, ep)
            for p, ep in (
                await session.execute(select(Project, DeploymentEndpoint).join(DeploymentEndpoint))
            ).all()
        }
        slugs = set((await session.scalars(select(Project.slug))).all())
    for url in list(items):
        parsed = urlsplit(url)
        path = parsed.path.lower().rstrip("/")
        if path in {"/health", "/api/health", "/api/compare"} and url not in existing:
            root = parsed._replace(path="/").geturl()
            if root in items:
                items[root].setdefault("paths", []).append(parsed.path)
                items[root]["occurrences"] += items.pop(url)["occurrences"]
    for url, item in list(items.items()):
        if item.get("possible_build_url") and item["repo"] and url not in existing:
            alias = next(
                (
                    other
                    for other in items.values()
                    if other["repo"] == item["repo"]
                    and other["platform"] == "vercel"
                    and not other.get("possible_build_url")
                    and any(s.endswith((":homepage", ":production")) for s in other["sources"])
                ),
                None,
            )
            if alias:
                alias.setdefault("build_urls", []).append(url)
                alias["occurrences"] += items.pop(url)["occurrences"]
    group_pages(items, set(existing))
    items = dict(sorted(items.items(), key=lambda entry: bool(entry[1].get("possible_build_url"))))
    for link, item in sorted(items.items()):
        pair = existing.get(link)
        if pair:
            project, endpoint = pair
            slug = project.slug
            item["already_registered"] = bool(project.approved and endpoint.approved)
            item["paused"] = bool(
                item["already_registered"] and not (project.enabled and endpoint.enabled)
            )
        else:
            stem = item["repo"] or urlsplit(link).hostname or "app"
            stem = re.sub("[^a-z0-9]+", "-", stem.lower()).strip("-")[:68] or "app"
            slug = stem
            i = 1
            while slug in slugs:
                i += 1
                slug = f"{stem}-{i}"
            slugs.add(slug)
            item.update(already_registered=False, paused=False)
        item["slug"] = slug
    return {
        "status": "partial" if errors else "ok",
        "excluded_retired_count": len(excluded),
        "merged_occurrences": sum(i["occurrences"] - 1 for i in items.values()),
        "remaining_slots": cfg_options["limit"]
        - sum(e.approved and e.url not in retired for _, e in existing.values()),
        "relationship_hints": relationship_hints(items.values()),
        "discovered_count": len(items),
        "items": list(items.values()),
        "errors": errors,
        "stats": stats,
        "note": "Review ownership before registration. Discovery never probes links.",
    }
