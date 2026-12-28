from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from deployguard.browser import runner
from deployguard.monitoring import http_checker as hc


@pytest.mark.parametrize("mode", ["timeout", "reset", "blocked", "loop", "exhausted"])
async def test_redirect_budget(monkeypatch, mode):
    visits = []
    validated = []

    def validate(url, *a):
        validated.append(url)
        if mode == "blocked" and url.endswith("/next"):
            raise hc.UnsafeURLError("blocked")
        return SimpleNamespace(scheme="https", hostname="demo.example.org", port=443)

    def respond(req):
        visits.append(req.url.path)
        if req.url.path == "/" or mode == "loop":
            return httpx.Response(302, headers={"Location": "/next"})
        if mode == "exhausted" or len(visits) == 2:
            error = httpx.ConnectError if mode == "reset" else httpx.ReadTimeout
            raise error("temporary", request=req)
        return httpx.Response(200, text="ok")

    monkeypatch.setattr(hc, "validate_public_url", validate)
    monkeypatch.setattr(
        hc,
        "check_tls_certificate",
        AsyncMock(return_value=SimpleNamespace(valid=True, days_remaining=55)),
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        obs, cls = await hc.probe_endpoint("https://demo.example.org/", "generic", client=client)
    if mode in {"blocked", "loop"}:
        assert len(visits) == (1 if mode == "blocked" else 5)
        assert cls.evidence["probe_attempts"] == 1
    else:
        count = 3 if mode == "exhausted" else 2
        assert visits == ["/", "/next"] * count
        assert validated.count("https://demo.example.org/next") == count
        assert cls.state == ("UNKNOWN" if mode == "exhausted" else "HEALTHY")


async def test_eight_second_api_error(monkeypatch):
    from playwright.async_api import Route

    async def serve(route):
        if route.request.resource_type == "document":
            await route.fulfill(
                content_type="text/html",
                body="""<p>Welcome</p>
               <script>setTimeout(()=>fetch('/api/data'),8000)</script>""",
            )
        else:
            await route.fulfill(status=500, body="server error")

    monkeypatch.setattr(Route, "continue_", serve)
    monkeypatch.setattr(runner, "validate_public_url", lambda *a, **kw: None)
    r = await runner.run_smoke_test("https://demo.example.org/", "page_ready")
    assert r["rendered_ok"] and r["api_errors"] == 1
    assert (
        hc._browser_verdict(hc.ApplicationState.HEALTHY, "page_rendered", r, {}).state == "DEGRADED"
    )


@pytest.mark.parametrize("installed,sync", [(True, True), (True, False), (False, True)])
def test_upgrade_skill_sync(tmp_path, monkeypatch, installed, sync):
    from deployguard import cli

    monkeypatch.setattr(cli.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(cli, "init_db", lambda: None)
    monkeypatch.setattr(cli, "backup", lambda path: None)
    monkeypatch.setattr(cli, "get_settings", lambda: SimpleNamespace(project_root=tmp_path))
    old = tmp_path / ".agents/skills/wakequill/SKILL.md"
    if installed:
        old.parent.mkdir(parents=True)
        old.write_text("custom")
    cli.upgrade(claude=True, sync_installed=sync)
    selected = tmp_path / ".claude/skills/wakequill/SKILL.md"
    assert selected.is_file()
    if installed and sync:
        assert old.read_bytes() == selected.read_bytes()
        assert (
            next((tmp_path / ".agents").glob("wakequill-backup-*/SKILL.md")).read_text() == "custom"
        )
    elif installed:
        assert old.read_text() == "custom"
    else:
        assert not old.exists()


@pytest.mark.parametrize("case", ["reset", "ssl", "429", "invalid"])
async def test_github_transport(case):
    import ssl

    from deployguard.intelligence.changes import GitHubUnavailable, github

    attempts = []

    def respond(req):
        attempts.append(1)
        if case == "reset" and len(attempts) == 1:
            raise ConnectionResetError()
        if case == "ssl":
            raise ssl.SSLError("private detail")
        if case == "429":
            return httpx.Response(429)
        if case == "invalid":
            return httpx.Response(200, text="not json")
        return httpx.Response(200, json=[])

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        if case == "reset":
            assert await github(client, "/test") == []
        else:
            with pytest.raises(GitHubUnavailable) as exc:
                await github(client, "/test")
            assert "private detail" not in str(exc.value)
    assert len(attempts) == {"reset": 2, "ssl": 3, "429": 1, "invalid": 1}[case]


@pytest.mark.parametrize(
    "host,path,method,expected",
    [
        ("demo.streamlit.app", "/api/v2/app/status", "GET", True),
        ("other.streamlit.app", "/api/v2/app/status", "GET", False),
        ("demo.streamlit.app", "/api/v2/app/status", "POST", False),
        ("demo.streamlit.app", "/api/v2/app/status/details", "GET", False),
    ],
)
def test_platform_status_poll(host, path, method, expected):
    assert (
        runner.streamlit_status_poll("https://demo.streamlit.app/", f"https://{host}{path}", method)
        is expected
    )


async def test_slow_runtime_download(monkeypatch):
    import asyncio

    from playwright.async_api import Route

    async def serve(route):
        if route.request.resource_type == "document":
            await route.fulfill(
                content_type="text/html",
                body="""<p>Starting runtime</p><script>fetch('/model.wasm')</script>""",
            )
        else:
            await asyncio.sleep(15)
            await route.fulfill(status=500, body="runtime unavailable")

    monkeypatch.setattr(Route, "continue_", serve)
    monkeypatch.setattr(runner, "validate_public_url", lambda *a, **kw: None)
    r = await runner.run_smoke_test("https://demo.example.org/", "page_ready")
    assert r["pending_requests"] == 0 and r["api_errors"] == 1
