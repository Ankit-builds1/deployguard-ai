"""Regression cases for the 20 deployment audit findings."""

import re
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import select
from typer.testing import CliRunner

from deployguard import __version__, cli
from deployguard.adapters import ProbeObservation, get_adapter
from deployguard.analytics.reliability import slo_status
from deployguard.browser import runner
from deployguard.database.models import DeploymentEndpoint, HealthCheck
from deployguard.database.session import get_session
from deployguard.mcp import server
from deployguard.monitoring import http_checker as checks
from deployguard.monitoring import links
from deployguard.monitoring.inventory import Inventory, group_pages
from deployguard.scheduler.lease import usage


@pytest.mark.parametrize(
    ("page", "marker"),
    [
        ("asset", "asset_load_failed"),
        ("api", "browser_runtime_errors"),
        ("streamlit", "page_rendered"),
        ("gradio", "page_rendered"),
    ],
)
async def test_browser(page, marker, monkeypatch):
    from playwright.async_api import Route

    documents = {
        "asset": '<script src="/app.js?key=private"></script>Loading',
        "api": '<script>fetch("https://api.example.org/data").catch(()=>{})</script>Ready',
        "streamlit": '<div data-testid="stAppViewContainer">'
        '<div data-testid="stElementContainer">Home</div></div>',
        "gradio": '<div class="gradio-container"><button>Run</button></div>',
    }

    async def respond(route):
        if route.request.resource_type == "document":
            await route.fulfill(content_type="text/html", body=documents[page])
        else:
            await route.abort()

    monkeypatch.setattr(Route, "continue_", respond)
    monkeypatch.setattr(runner, "validate_public_url", lambda *args, **kwargs: None)
    result = await runner.run_smoke_test("https://fixture.onrender.com/", "page_ready")
    if "Executable doesn't exist" in result.get("error", ""):
        pytest.skip("Chromium unavailable")
    assert result.get("rendered_ok"), result
    verdict = checks._browser_verdict(checks.ApplicationState.HEALTHY, "page_rendered", result, {})
    assert verdict.evidence["browser"]["marker"] == marker
    if page == "asset":
        assert result["attempts"] == 3 and "private" not in str(result["asset_failures"])
    elif page == "api":
        assert "api.example.org" in result["dependencies"]
    else:
        assert result["framework"] == page


async def test_space_and_knowledge(monkeypatch):
    url = "https://huggingface.co/spaces/sample/demo"
    obs = ProbeObservation(url, "huggingface", http_status=200, dns_resolved=True)
    obs.platform_api_data = {"stage": "RUNNING", "host": "https://sample-demo.hf.space"}
    browse = AsyncMock(return_value={"rendered_ok": True})
    monkeypatch.setattr(checks, "_browse", browse)
    await server.register_project("demo", "Demo", url, confirm=True)
    async with get_session() as session:
        ep = await session.scalar(select(DeploymentEndpoint))
        await checks.verify_in_browser(ep, obs, get_adapter("huggingface").classify(obs))
        browse.assert_awaited_once_with("https://sample-demo.hf.space/", "page_ready")
        assert checks.space_url("https://other.example.org") is None
        ep.current_state = "DOWN"
        session.add(
            HealthCheck(
                endpoint_id=ep.id,
                classified_state="DOWN",
                evidence={"runtime_error": "Launch timed out, workload unavailable"},
            )
        )
        await session.commit()
    result = await server.diagnose_incident("demo")
    assert "hf_runtime_error_launch_timeout" in str(result)


def test_groups():
    items = {}
    inv = Inventory("github", "", items, [])
    for path in ["/**", "/trace", "/runs"]:
        inv.add("https://demo.vercel.app" + path, "readme", "org/index")
    for path in ["/app/", "/app/path", "/another/"]:
        inv.add("https://org.github.io" + path, "readme", "org/index")
    group_pages(items, set())
    assert len(items) == 3
    assert items["https://demo.vercel.app/"]["paths"] == ["/trace", "/runs"]
    assert not items["https://demo.vercel.app/"]["repo"]


async def test_resume(monkeypatch):
    async def get(self, url, **kwargs):
        request = httpx.Request("GET", url)
        if url.endswith("/repos"):
            return httpx.Response(
                200,
                json=[
                    {"full_name": "org/a"},
                    {"full_name": "org/b", "homepage": "https://b.example.org"},
                ],
                request=request,
            )
        if "/b/" in url:
            return httpx.Response(
                403,
                headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": "123"},
                request=request,
            )
        return httpx.Response(200, json=[], request=request)

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    r = await server.discover_deployments(["github"], "org")
    assert r["status"] == "partial" and r["items"][0]["repo"] == "org/b"
    stats = r["stats"]["github"]
    assert stats["resume_offset"] == 1 and stats["reset"] == "123"


async def test_edited_registry():
    url = "https://demo.example.org/"
    await server.register_project("demo", "Demo", url, confirm=True)
    await server.manage_registry("repository", slug="demo", repo="org/demo", confirm=True)
    await server.manage_registry("edit", [url], new_url="https://other.example.org", confirm=True)
    p = (await server.list_projects(True))[0]
    assert p["github_repo"] == "org/demo"
    assert sorted((ep["enabled"], ep["approved"]) for ep in p["endpoints"]) == [
        (False, True),
        (True, True),
    ]
    assert url in (await server.manage_registry())["retired"]
    await server.pause_monitoring("demo")
    assert "Disabled" in (await server.check_project_health("demo"))["error"]
    assert (await usage())["cycles"] == 0


async def test_rendered_links(monkeypatch):
    url = "https://demo.example.org/"
    get = AsyncMock(
        side_effect=[(200, url, '<img src="/a.png">')] + [httpx.ConnectError("offline")] * 3
    )
    monkeypatch.setattr(links, "safe_get", get)
    monkeypatch.setattr(
        runner,
        "run_smoke_test",
        AsyncMock(return_value={"rendered_ok": True, "links": [url + "js"]}),
    )
    report = await links.check_page_links(url, 1, True)
    assert not report["broken"] and report["unverified"][0]["link"] == url + "js"
    assert get.await_count == 4


def test_upgrade(tmp_path):
    cli_runner = CliRunner()
    assert __version__ in cli_runner.invoke(cli.app, ["--version"]).output
    directory = tmp_path / "skills"
    args = ["install-skill", str(directory)]
    assert cli_runner.invoke(cli.app, args).exit_code == 0
    assert cli_runner.invoke(cli.app, args).exit_code != 0
    assert cli_runner.invoke(cli.app, [*args, "--upgrade"]).exit_code == 0
    assert list(tmp_path.glob("wakequill-backup-*/SKILL.md"))


def test_short_history():
    row = SimpleNamespace(checked_at=datetime.now(UTC), classified_state="HEALTHY")
    assert slo_status(30, 31, 95, [row] * 31)["met"] is None


def test_readme_links():
    root = Path(__file__).parents[2]
    for url in re.findall(r'href="([^"]+)"', (root / "README.md").read_text(encoding="utf8")):
        assert url.startswith(("https://", "#"))
        if "/blob/main/" in url:
            assert (root / url.split("/blob/main/")[1]).is_file()


async def test_http_transfer_clock(monkeypatch):
    clock = [0.0]

    async def respond(request):
        clock[0] += 4
        await request.extensions["trace"]("http11.send_request_headers.started", {})
        clock[0] += 0.25
        return httpx.Response(200, text="ready")

    monkeypatch.setattr(checks, "time", SimpleNamespace(perf_counter=lambda: clock[0]))
    monkeypatch.setattr(checks, "validate_public_url", lambda *a: SimpleNamespace(scheme="http"))
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        obs, _ = await checks.probe_endpoint("http://fixture.example.org", "generic", client=client)
    assert obs.total_response_ms == 250


async def test_version_and_duplicate():
    assert (await server.get_scheduler_status())["version"] == __version__
    args = dict(slug="demo", url="https://demo.example.org", confirm=True)
    await server.register_project(name="Demo", **args)
    result = await server.register_project(name="Other", github_repo="sample/demo", **args)
    assert result["ignored_fields"] == ["name", "github_repo"]
