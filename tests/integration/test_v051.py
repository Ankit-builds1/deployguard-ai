"""Regression cases from independent audits."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from deployguard.browser import journeys, runner
from deployguard.database.models import ApplicationState as State
from deployguard.database.models import JobExecution
from deployguard.database.session import get_session
from deployguard.mcp import server
from deployguard.monitoring import http_checker as checks
from deployguard.monitoring import links
from deployguard.monitoring.inventory import Inventory
from deployguard.scheduler.lease import usage
from deployguard.security.url_validator import UnsafeURLError, is_public_ip


def test_nat64():
    assert is_public_ip("64:ff9b::808:808")
    for ip in ("a00:5", "7f00:1", "a9fe:a9fe", "c0a8:1", "0:0", "e000:1"):
        assert not is_public_ip("64:ff9b::" + ip)


def test_telemetry():
    target = "https://demo.streamlit.app"
    path = target + "/api/v1/app/event/open"
    assert runner.platform_event_denied(target, path, 403, "POST")
    for url, status in [
        (target + "/api/predict", 403),
        (path, 500),
        (path.replace("demo", "other"), 403),
    ]:
        assert not runner.platform_event_denied(target, url, status, "POST")


@pytest.mark.parametrize(
    "state,extra,expected",
    [
        (State.HEALTHY, {"network_errors": 1}, State.UNKNOWN),
        (State.HEALTHY, {"api_errors": 1}, State.DEGRADED),
        (State.SLEEPING, {"asset_failures": ["x"]}, State.SLEEPING),
        (State.HEALTHY, {"asset_failures": ["x"], "missing_assets": 1}, State.DEGRADED),
    ],
)
def test_verdict(state, extra, expected):
    assert checks._browser_verdict(state, "test", extra, {}).state == expected


async def test_dns_and_slow(monkeypatch):
    def failed(*args):
        raise UnsafeURLError("DNS resolution failed")

    monkeypatch.setattr(checks, "validate_public_url", failed)
    _, r = await checks.probe_endpoint("https://demo.example.org", "generic")
    assert r.state == State.UNKNOWN and r.confidence < 0.5
    obs = SimpleNamespace(
        dns_resolved=True,
        http_status=200,
        total_response_ms=6000,
        redirect_chain=[],
        timed_out=False,
    )
    slow = checks.ClassificationResult(
        State.DEGRADED, 0.85, {"http_status": 200, "total_response_ms": 6000}
    )
    fake = AsyncMock(return_value=(obs, slow))
    monkeypatch.setattr(checks, "_probe", fake)
    await checks.probe_endpoint("https://demo.vercel.app", "vercel")
    assert fake.await_count == 2 and checks.needs_browser(SimpleNamespace(platform="vercel"), slow)


async def test_registry_and_budget():
    url = "https://demo.example.org/path"
    await server.check_all_projects()
    await server.verify_page_content("demo", url, "hello", True)
    assert (await usage())["cycles"] == 0
    assert (await server.manage_registry("retire", [url], True))["changes"][0][
        "registered"
    ] is False
    await server.register_project("demo", "Demo", url, confirm=True)
    duplicate = await server.bulk_register_projects([{"url": url + "/", "slug": "demo"}])
    assert duplicate["skipped"][0]["reason"] == "trailing_slash_variant"
    change = (await server.set_endpoint_limit(60))["changes"][0]
    assert change["after"] == 60 and change["used"] == 1
    await server.manage_registry(
        "edit", [url], new_url="https://demo.example.org/new", confirm=True
    )
    old = next(e for e in (await server.get_project("demo"))["endpoints"] if e["url"] == url)
    assert old["retired"] and not old["enabled"]


async def test_expire():
    await server.manage_registry()
    async with get_session() as s:
        s.add(
            JobExecution(
                job_name="scheduled_health_check",
                mode="manual",
                status="running",
                started_at=datetime.now(UTC),
                summary={},
            )
        )
        await s.commit()
    assert (await usage())["last_run"]["status"] == "expired"


async def test_request_retry(monkeypatch):
    items = {}
    inv = Inventory("github", None, items, [])
    inv.add("https://demo-abc123456-owner.vercel.app", "deployment")
    assert next(iter(items.values()))["possible_build_url"]
    client = SimpleNamespace(get=AsyncMock(side_effect=[OSError(), httpx.Response(200)]))
    assert (await inv.read(client, "/test")).status_code == 200
    fetch = AsyncMock(side_effect=[OSError(), OSError(), (200, "", "")])
    monkeypatch.setattr(links, "_get", fetch)
    assert (await links.safe_get(client, "https://demo.example.org"))[0] == 200


async def test_app_frame(monkeypatch):
    from playwright.async_api import Route

    url = "https://demo.streamlit.app/"

    async def respond(route):
        body = (
            '<iframe src="/inner"></iframe>Hosted with Streamlit'
            if route.request.url == url
            else '<main data-testid="stAppViewContainer">Visible inside app</main>'
        )
        await route.fulfill(content_type="text/html", body=body)

    monkeypatch.setattr(Route, "continue_", respond)
    monkeypatch.setattr(journeys, "validate_public_url", lambda *a: None)
    j = journeys.Journey(
        name="verify-content",
        project="demo",
        url=url,
        steps=[journeys.Step(open=url), journeys.Step(see="Visible inside app")],
    )
    await journeys._in_chromium(j)


async def test_platform_requests(monkeypatch):
    from playwright.async_api import Route

    url = "https://fixture.streamlit.app/"

    async def serve(route):
        req = route.request
        if req.resource_type == "document":
            await route.fulfill(
                content_type="text/html",
                body="""
            <main data-testid="stAppViewContainer">
            <div data-testid="stElementContainer">Ready</div></main>
            <script>
            fetch('/api/v1/app/event/open',{method:'POST'})
            fetch('/api/v2/user/details')
            </script><script src="https://cdn.segment.com/analytics.js"></script>""",
            )
        elif req.resource_type == "script":
            await route.abort()
        else:
            await route.fulfill(status=403 if req.method == "POST" else 404, body="")

    monkeypatch.setattr(Route, "continue_", serve)
    monkeypatch.setattr(runner, "validate_public_url", lambda *a, **kw: None)
    result = await runner.run_smoke_test(url, "streamlit_default")
    assert result["rendered_ok"] and not result["api_errors"]
    assert (
        result["analytics_errors"]
        == result["platform_event_403"]
        == result["anonymous_profile_404"]
        == 1
    )
    assert result["attempts"] == 1


async def test_css_encoding(monkeypatch):
    monkeypatch.setattr(links, "validate_public_url", lambda *a: None)

    def respond(request):
        assert "br" in request.headers["accept-encoding"]
        return httpx.Response(200)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        assert (await links.safe_get(client, "https://demo.example.org/theme.css?v=1"))[0] == 200


def test_avatar_scope():
    target = "https://demo.hf.space/"
    api = "https://huggingface.co/api/organizations/demo/avatar"
    assert runner.missing_space_avatar(target, api, 404, "GET")
    assert not runner.missing_space_avatar(target, api, 503, "GET")
    assert not runner.missing_space_avatar(target, api.replace("avatar", "predict"), 404, "GET")
    assert not runner.missing_space_avatar("https://demo.example.org", api, 404, "GET")
