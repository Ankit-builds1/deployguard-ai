"""Account inventory through simulated API responses and the real registry."""

import json
from unittest.mock import AsyncMock

import httpx
from typer.testing import CliRunner

from deployguard.adapters import ProbeObservation, get_adapter
from deployguard.cli import app
from deployguard.config.settings import get_settings
from deployguard.mcp import server
from deployguard.monitoring import http_checker
from deployguard.monitoring.inventory import HOSTS


def fake_accounts(monkeypatch):
    cfg = get_settings()
    for name in HOSTS:
        monkeypatch.setattr(cfg, name + "_token", "fixture-" + name)
    monkeypatch.setattr(cfg, "cloudflare_account_id", "test")
    calls = []

    async def get(self, url, **kwargs):
        req = httpx.Request("GET", url, params=kwargs["params"], headers=kwargs["headers"])
        source = next(p for p, host in HOSTS.items() if req.url.host == host)
        assert req.headers["Authorization"] == "Bearer fixture-" + source
        assert not kwargs["follow_redirects"]
        path = req.url.path
        calls.append(path)

        def reply(body, headers=None):
            return httpx.Response(200, json=body, headers=headers, request=req)

        if path == "/user/repos":
            assert req.url.params["visibility"] == "all"
            if req.url.params["page"] == "2":
                return reply(
                    [
                        {
                            "full_name": "owner/demo",
                            "private": True,
                            "homepage": "https://demo.vercel.app",
                        }
                    ]
                )
            return reply([], {"Link": '<https://api.github.com/user/repos?page=2>; rel="next"'})
        if path.endswith("/readme"):
            return httpx.Response(
                200,
                text="https://demo.vercel.app/ https://bad.vercel.app/?secret=abc "
                "https://localhost/ https://other.netlify.app",
                request=req,
            )
        if path.endswith("/deployments"):
            return reply(
                [{"environment": "production", "id": 5}, {"environment": "preview", "id": 6}]
            )
        if path.endswith("/5/statuses"):
            return reply([{"state": "success", "environment_url": "https://demo.example.org/"}])
        if source == "vercel":
            if "until" in req.url.params:
                return reply({"pagination": {}, "projects": []})
            return reply(
                {
                    "pagination": {"next": 123},
                    "projects": [{"targets": {"production": {"alias": ["demo.vercel.app"]}}}],
                }
            )
        if source == "render":
            if "cursor" in req.url.params:
                return reply([])
            return reply(
                [
                    {
                        "cursor": "next",
                        "service": {"serviceDetails": {"url": "https://demo.onrender.com"}},
                    }
                ]
            )
        if source == "netlify":
            return reply([{"ssl_url": "https://other.netlify.app/"}])
        if source == "cloudflare":
            return reply(
                {"result": [{"domains": ["site.pages.dev"]}], "result_info": {"total_pages": 1}}
            )
        if path.endswith("whoami-v2"):
            return reply({"name": "owner"})
        if path == "/api/spaces":
            return reply([{"id": "owner/space"}])
        raise AssertionError(path)

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    return calls


async def test_inventory_to_health(monkeypatch):
    calls = fake_accounts(monkeypatch)
    report = await server.discover_deployments(list(HOSTS), include_private=True)
    assert report["errors"] == []
    assert report["discovered_count"] == 6
    assert calls.count("/user/repos") == 2
    assert calls.count("/v9/projects") == 2
    assert "fixture-" not in str(report)
    assert await server.list_projects(include_disabled=True) == []
    item = next(i for i in report["items"] if i["url"] == "https://demo.vercel.app/")
    assert len(item["sources"]) == 3
    slug = item["slug"]
    assert (
        await server.register_project(
            slug, "Demo", item["url"], github_repo=item["repo"], confirm=True
        )
    )["status"] == "registered"

    async def probe(url, platform, **kwargs):
        obs = ProbeObservation(url, platform, dns_resolved=True, http_status=200)
        return obs, get_adapter(platform).classify(obs)

    monkeypatch.setattr(http_checker, "probe_endpoint", probe)
    monkeypatch.setattr(
        http_checker, "run_smoke_test", AsyncMock(return_value={"rendered_ok": True})
    )
    assert (await server.check_project_health(slug))["states"] == {"HEALTHY": 1}
    await server.pause_monitoring(slug)
    assert (await server.discover_deployments(["vercel"]))["items"][0]["paused"]


async def test_private_is_opt_in_and_partial(monkeypatch):
    assert (await server.discover_github_deployments(include_private=True))["status"] == "partial"
    fake_accounts(monkeypatch)

    async def denied(self, url, **kwargs):
        assert "/users/owner/repos" in url or "render.com" in url
        return httpx.Response(403, json={"message": "private error"})

    monkeypatch.setattr(httpx.AsyncClient, "get", denied)
    result = await server.discover_deployments(["github", "render"], "owner")
    assert result["status"] == "partial" and len(result["errors"]) == 2
    assert "private error" not in str(result)
    monkeypatch.setattr(get_settings(), "kill_switch", True)
    assert (await server.discover_deployments())["status"] == "skipped"


def test_review_file(tmp_path, monkeypatch):
    fake_accounts(monkeypatch)
    file = tmp_path / "review.json"
    run = CliRunner()
    result = run.invoke(app, ["discover", "--providers", "vercel,netlify", "--output", str(file)])
    assert result.exit_code == 0, result.output
    assert len(json.loads(file.read_text())) == 2
    assert run.invoke(app, ["import-links", str(file), "--confirm"]).exit_code == 0
