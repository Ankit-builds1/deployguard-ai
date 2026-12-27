"""Exercise the manual worker with the real registry, adapters and SQL transactions."""

from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import func, select

from deployguard.adapters import ProbeObservation, get_adapter
from deployguard.config.settings import get_settings
from deployguard.database import session as db
from deployguard.database.models import BrowserCheck, DeploymentEndpoint, HealthCheck, Incident
from deployguard.database.seed import seed_deployments, seed_policies
from deployguard.monitoring import http_checker as checks
from deployguard.monitoring.cloud import monitor_once


@pytest.fixture
async def registry(tmp_path, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-only")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "test")
    monkeypatch.setenv("DEPLOYGUARD_KILL_SWITCH", "false")
    get_settings.cache_clear()
    engine = db.get_engine(f"sqlite+aiosqlite:///{tmp_path / 'worker.db'}")
    monkeypatch.setattr(db, "_engine", engine)
    monkeypatch.setattr(db, "_session_factory", None)
    monkeypatch.setattr("deployguard.browser.journeys.load_journeys", lambda: [])
    try:
        await db.init_db()
        config = get_settings().project_root / "configs"
        async with db.get_session() as session:
            await seed_policies(session, config / "policies.yaml")
            await seed_deployments(session, config / "deployments.yaml")
        yield
    finally:
        await engine.dispose()
        get_settings.cache_clear()


async def test_cloud_cycle(registry, monkeypatch):
    healthy = False

    async def probe(url, platform, **kwargs):
        obs = ProbeObservation(url, platform, dns_resolved=True, http_status=200)
        if platform == "huggingface":
            obs.platform_api_data = {"stage": "RUNNING"}
        if platform == "github_pages" and not healthy:
            obs.http_status = 404
        return obs, get_adapter(platform).classify(obs)

    async def asleep(url, scenario_name="default", **kwargs):
        if scenario_name == "streamlit_default":
            return {"sleep_screen_detected": True}
        return {"rendered_ok": True}

    browser = AsyncMock(side_effect=asleep)
    telegram = AsyncMock(return_value=httpx.Response(200, json={"ok": False}))
    monkeypatch.setattr(checks, "probe_endpoint", probe)
    monkeypatch.setattr(checks, "run_smoke_test", browser)
    monkeypatch.setattr(httpx.AsyncClient, "post", telegram)
    report = await monitor_once(notify=True)
    from deployguard.monitoring.history import last_batch

    snapshot = await last_batch()
    assert len(snapshot) == 17
    assert sum(row["browser_checked"] for row in snapshot) == 12
    assert report["checks_read_back"] == 17
    assert report["browser_checks"] == 12
    assert report["http_only"] == 0
    assert report["telegram_error"] == "telegram_rejected"
    assert report["states"] == {"HEALTHY": 8, "DOWN": 2, "SLEEPING": 7}
    assert report["telegram"] == "failed"
    assert telegram.await_count == 2
    telegram.return_value = httpx.Response(200, json={"ok": True})
    assert (await monitor_once(True))["telegram"] == "sent"
    assert (await monitor_once(True))["telegram"] == "deduplicated"
    assert telegram.await_count == 3
    assert (await monitor_once(mode="cloud"))["deferred"]
    healthy = True
    browser.side_effect = None
    browser.return_value = {"rendered_ok": True}
    assert (await monitor_once(True))["states"] == {"HEALTHY": 17}
    async with db.get_session() as session:
        assert await session.scalar(select(func.count(HealthCheck.id))) == 68
        assert await session.scalar(select(func.count(BrowserCheck.id))) == 50
        incidents = (await session.scalars(select(Incident))).all()
        assert len(incidents) == 9
        assert all(i.status == "resolved" and i.resolved_at for i in incidents)
        ep = await session.get(DeploymentEndpoint, 1)
        ep.approved = False
        await session.commit()
    assert (await monitor_once())["checks_read_back"] == 16


@pytest.mark.parametrize(
    "result, expected",
    [
        ({"error": "timeout", "rendered_ok": True}, "UNKNOWN"),
        ({"runtime_error": True}, "DOWN"),
        ({}, "UNKNOWN"),
        ({"sleep_screen_detected": True, "rendered_ok": True}, "SLEEPING"),
    ],
)
async def test_browser_evidence(monkeypatch, result, expected):
    obs = ProbeObservation(
        "https://example.streamlit.app", "streamlit", dns_resolved=True, http_status=200
    )
    assert get_adapter("streamlit").classify(obs).state.value == "UNKNOWN"
    monkeypatch.setattr(checks, "run_smoke_test", AsyncMock(return_value=result))
    assert (await checks.verify_streamlit(obs.url, obs)).state.value == expected


async def test_lease_and_limits(registry, monkeypatch):
    from deployguard.scheduler.lease import cycle

    settings = get_settings()
    async with cycle("manual") as first:
        assert first["job_id"]
        async with cycle("cloud") as other:
            assert other["status"] == "skipped_locked"
    monkeypatch.setattr(settings, "monthly_cycles", 1)
    assert (await monitor_once())["status"] == "skipped_budget"
    monkeypatch.setattr(settings, "kill_switch", True)
    assert (await monitor_once())["reason"] == "kill_switch_enabled"


async def test_scheduled_cycle_and_pause(registry, monkeypatch):
    from deployguard.database.models import JobExecution
    from deployguard.scheduler.service import run_scheduled_check_cycle

    async def probe(url, platform, **kwargs):
        obs = ProbeObservation(url, platform, dns_resolved=True, http_status=200)
        obs.platform_api_data = {"stage": "RUNNING"}
        return obs, get_adapter(platform).classify(obs)

    monkeypatch.setattr(checks, "probe_endpoint", probe)
    monkeypatch.setattr(checks, "run_smoke_test", AsyncMock(return_value={"rendered_ok": True}))
    first = await run_scheduled_check_cycle(mode="cloud")
    assert first["checked"] == 17 and first["states"] == {"HEALTHY": 17}
    assert (await run_scheduled_check_cycle(mode="cloud"))["deferred"]
    async with db.get_session() as session:
        job = await session.get(JobExecution, first["job_id"])
        assert job.status == "completed" and job.summary["checked"] == 17


async def test_failed_cycle_releases_lease(registry, monkeypatch):
    from deployguard.database.models import JobExecution
    from deployguard.scheduler.lease import cycle

    monkeypatch.setattr(get_settings(), "max_endpoints", 3)
    with pytest.raises(RuntimeError, match="budget"):
        await monitor_once()
    async with db.get_session() as session:
        job = await session.scalar(select(JobExecution))
        assert job.status == "failed" and job.finished_at
    async with cycle("manual") as new:
        assert new["job_id"] != job.id


@pytest.mark.parametrize("live, succeeds", [(True, True), (True, False), (False, False)])
async def test_portfolio_recovery(registry, monkeypatch, live, succeeds):
    from deployguard.database.models import RecoveryAttempt
    from deployguard.recovery import readiness

    visited = set()

    async def probe(url, platform, **kwargs):
        obs = ProbeObservation(url, platform, dns_resolved=True, http_status=200)
        if platform == "huggingface":
            obs.platform_api_data = {
                "stage": "RUNNING"
                if succeeds and readiness.space_url(url) in visited
                else "SLEEPING",
                "id": url.split("/spaces/")[1],
                "hardware": "cpu-basic",
                "host": readiness.space_url(url),
            }
        if platform == "generic":
            assert url == "https://example-test10.hf.space/"
            visited.add(url)
        return obs, get_adapter(platform).classify(obs)

    async def browser(url, **kwargs):
        if kwargs.get("click_wake_if_sleeping"):
            assert url.endswith(".streamlit.app/")
            visited.add(url)
            return {"wake_clicked": True}
        return (
            {"rendered_ok": True}
            if succeeds and url in visited
            else {"sleep_screen_detected": True}
        )

    monkeypatch.setattr(get_settings(), "dry_run", not live)
    monkeypatch.setattr(checks, "probe_endpoint", probe)
    monkeypatch.setattr(readiness, "probe_endpoint", probe)
    monkeypatch.setattr(checks, "run_smoke_test", browser)
    monkeypatch.setattr(readiness, "run_smoke_test", browser)
    monkeypatch.setattr(readiness.asyncio, "sleep", AsyncMock())
    selected = {"fixture-10", "fixture-5"}
    report = await monitor_once(mode="cloud", recover=True, projects=selected)
    assert report["states"] == {"HEALTHY" if succeeds else "SLEEPING": 2}
    assert len(visited) == (2 if live else 0)
    assert report["checks_read_back"] == 2
    if live:
        assert report["recovery"] == {"recovered" if succeeds else "unverified": 2}
    if live and not succeeds:
        repeat = await monitor_once(mode="demo", recover=True, projects=selected)
        assert repeat["recovery"] == {"verification_only": 2}
        assert list(repeat["follow_up"].values()) == ["SLEEPING", "SLEEPING"]
        assert repeat["demo"]["score"] == 0
    async with db.get_session() as session:
        assert await session.scalar(select(func.count(RecoveryAttempt.id))) == (2 if live else 0)


@pytest.mark.parametrize(
    "stage,hardware",
    [
        ("PAUSED", "cpu-basic"),
        ("SLEEPING", "t4-small"),
        ("SLEEPING", None),
        ("BUILD_ERROR", "cpu-basic"),
    ],
)
async def test_no_unsafe_wake(registry, monkeypatch, stage, hardware):
    from deployguard.recovery import readiness

    async def probe(url, platform, **kwargs):
        obs = ProbeObservation(url, platform, dns_resolved=True, http_status=200)
        obs.platform_api_data = {
            "stage": stage,
            "hardware": hardware,
            "id": url.split("/spaces/")[1],
        }
        return obs, get_adapter(platform).classify(obs)

    monkeypatch.setattr(checks, "probe_endpoint", probe)
    wake = AsyncMock()
    monkeypatch.setattr(readiness, "wake", wake)
    await monitor_once(mode="cloud", recover=True, projects={"fixture-10"})
    wake.assert_not_awaited()


async def test_demo_report_and_selection(registry, monkeypatch):
    from deployguard.monitoring import cloud
    from deployguard.recovery import readiness

    async def probe(url, platform, **kwargs):
        obs = ProbeObservation(url, platform, dns_resolved=True, http_status=200)
        return obs, get_adapter(platform).classify(obs)

    notify = AsyncMock(return_value={"status": "sent"})
    monkeypatch.setattr(cloud, "send_notification", notify)
    monkeypatch.setattr(checks, "probe_endpoint", probe)
    monkeypatch.setattr(checks, "run_smoke_test", AsyncMock(return_value={"rendered_ok": True}))
    monkeypatch.setattr(readiness, "run_smoke_test", AsyncMock(return_value={"rendered_ok": False}))
    with pytest.raises(ValueError, match="Unknown"):
        await monitor_once(mode="demo", projects={"invalid", "fixture-13"})
    report = await monitor_once(True, "demo", recover=True, projects={"fixture-9"})
    assert report["demo"]["ready"] == 1 and report["demo"]["score"] == 33
    assert "Ready 1/3" in notify.await_args.args[3]
    assert "UNVERIFIED" in notify.await_args.args[3]


def test_demo_schedule():
    from datetime import UTC, datetime, timedelta

    from deployguard.recovery.window import plan

    now = datetime(2026, 12, 14, 5, 0, tzinfo=UTC)
    assert plan(now, "", 15, 0) == [now]
    assert plan(now, "2026-12-14T11:00:00+05:30", 10, 30) == [
        now + timedelta(minutes=20),
        now + timedelta(minutes=60),
    ]
    for target in ("2026-12-14T05:00", "2026-12-15T05:00Z", "2026-12-13T05:00Z"):
        with pytest.raises(ValueError):
            plan(now, target, 15, 0)
