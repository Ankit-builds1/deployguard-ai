"""Offline checks for the 0.5 features."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from sqlalchemy import select
from typer.testing import CliRunner

from deployguard.browser import measure, runner
from deployguard.cli import app
from deployguard.database.models import DeploymentEndpoint, HealthCheck, Incident
from deployguard.database.session import get_session
from deployguard.mcp import server
from deployguard.monitoring import changes, cloud
from deployguard.registry import initialize


async def test_scores_history_bug_and_dashboard():
    await server.register_project("demo", "Demo", "https://demo.example.org/", confirm=True)
    assert (await server.get_health_scores())[0]["score"] is None
    async with get_session() as session:
        ep = await session.scalar(select(DeploymentEndpoint))
        h = HealthCheck(
            endpoint_id=ep.id,
            classified_state="HEALTHY",
            http_status=200,
            total_response_ms=125,
            tls_valid=True,
            evidence={"browser": {"marker": "page_rendered"}, "private": "do-not-export"},
        )
        session.add_all([h, Incident(endpoint_id=ep.id, title="private", detected_state="DOWN")])
        await session.commit()
    assert (await server.get_health_scores())[0]["score"] == 100
    assert {e["event"] for e in await server.get_deployment_timeline("demo")} == {
        "check",
        "incident",
    }
    preview = await server.generate_bug_report(h.id, "DOWN")
    assert "path" not in preview
    bug = await server.generate_bug_report(h.id, "DOWN", True)
    data = Path(bug["path"]).read_text(encoding="utf8")
    assert "example.org" not in data and "do-not-export" not in data
    html = await server.export_audit("html")
    path = Path(html["path"])
    assert "HEALTHY" in path.read_text(encoding="utf8")
    from playwright.async_api import async_playwright

    async with async_playwright() as p:
        browser = await p.chromium.launch()
        page = await browser.new_page()
        await page.goto(path.as_uri())
        assert await page.locator("tbody tr:visible").count() == 1
        await page.fill("#q", "not-present")
        assert await page.locator("tbody tr:visible").count() == 0
        await browser.close()


async def test_watch(monkeypatch):
    mock = AsyncMock(
        return_value={
            "items": [{"url": "https://demo.example.org/", "already_registered": False}],
            "errors": [],
            "status": "ok",
        }
    )
    monkeypatch.setattr(changes, "discover", mock)
    assert (await server.deployment_watch(["github"], "org"))["status"] == "preview"
    assert await changes.track(poll=True) == {}
    await server.deployment_watch(["github"], "org", confirm=True)
    assert len((await changes.track(poll=True))["new_candidates"]) == 1
    assert await changes.track(poll=True) == {}
    assert mock.await_count == 1
    assert await server.list_projects() == []
    await server.register_project("demo", "Demo", "https://demo.example.org/", confirm=True)
    assert (await server.deployment_watch())["pending"] == []
    await server.deployment_watch([], confirm=True)
    assert await changes.track(poll=True) == {}


async def test_portfolio(monkeypatch):
    from playwright.async_api import Route

    async def serve(route):
        await route.fulfill(
            content_type="text/html",
            body='<a href="https://github.com/demo">GitHub</a><a href="/resume.pdf">Resume</a>',
        )

    monkeypatch.setattr(Route, "continue_", serve)
    monkeypatch.setattr(runner, "validate_public_url", lambda *a, **k: None)
    monkeypatch.setattr(measure, "check_page_links", AsyncMock(return_value={"links_checked": 2}))
    result = await server.portfolio_doctor("https://demo.example.org")
    for mode in ["mobile", "desktop"]:
        metrics = result[mode][0]["metrics"]
        assert metrics["has_github"] and metrics["resume_link"]
        assert "ttfb_ms" in metrics and metrics["cls"] == 0
    assert result["links"]["links_checked"] == 2


async def test_smart_retry(monkeypatch):
    mock = AsyncMock(side_effect=[{"error": "ERR_SSL_PROTOCOL_ERROR"}, {"rendered_ok": True}])
    monkeypatch.setattr(measure, "run_smoke_test", mock)
    result = await server.test_website_performance("https://demo.example.org/")
    assert result["desktop"][0]["error_kind"] == "tls"
    assert result["desktop"][1]["diagnosis"] == "rendered"


def test_alerts():
    h = SimpleNamespace(classified_state="HEALTHY", tls_days_remaining=7, total_response_ms=6000)
    result = cloud._alert_lines([(SimpleNamespace(id=4), h)], {}, [], {}, {}, "cloud")
    assert set(result) == {"tls:4", "slow:4"}


def test_upgrade(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    result = CliRunner().invoke(app, ["upgrade", "--claude"])
    assert result.exit_code == 0, result.output
    assert (tmp_path / ".claude/skills/wakequill/SKILL.md").exists()
    assert list(tmp_path.glob("pre-upgrade*.db"))


async def test_doctor():
    await initialize()
    result = await server.wakequill_doctor()
    assert result["chromium"] == "ready"
    assert result["version"].startswith("0.5")


def test_restore_and_archive(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    cli = CliRunner()
    assert cli.invoke(app, ["upgrade"]).exit_code == 0
    source = next(tmp_path.glob("pre-upgrade*.db"))
    dest = tmp_path / "restored"
    result = cli.invoke(app, ["restore", str(source), str(dest)])
    assert result.exit_code == 0, result.exception
    assert (dest / "configs/deployments.yaml").is_file()
    assert cli.invoke(app, ["restore", str(source), str(dest)]).exit_code != 0
    assert cli.invoke(app, ["uninstall", "--confirm"]).exit_code == 0
    assert list(tmp_path.glob(".agents/wakequill-uninstalled-*/SKILL.md"))


def test_anonymous_profile():
    base = "https://fixture.streamlit.app"
    profile = base + "/api/v2/user/details"
    assert runner.anonymous_profile_missing(base, profile, 404, "GET")
    for url, status, method in [
        (profile, 500, "GET"),
        (profile, 404, "POST"),
        (base + "/predict", 404, "GET"),
        (profile.replace("fixture", "other"), 404, "GET"),
    ]:
        assert not runner.anonymous_profile_missing(base, url, status, method)


async def test_compare_portfolio(monkeypatch):
    async def sample(url, mode):
        return {
            "rendered_ok": True,
            "metrics": {
                "cgpa_mentions": ["8.10" if "first" in url else "8.2"],
                "profile_links": [
                    "https://github.com/sample/repo",
                    "https://github.com/test",
                    "https://github.com/login",
                    "https://linkedin.com/in/abc/",
                ],
            },
        }

    monkeypatch.setattr(measure, "run_smoke_test", sample)
    urls = ["https://first.example.org", "https://second.example.org"]
    report = await server.portfolio_doctor(urls[0], urls, False)
    assert len(report["comparisons"]) == 1 and "links" not in report
    assert report["consistency"] == {
        "review": ["cgpa"],
        "observed": {"github": ["test"], "linkedin": ["abc"], "cgpa": ["8.1", "8.2"]},
        "incomplete": [],
    }
