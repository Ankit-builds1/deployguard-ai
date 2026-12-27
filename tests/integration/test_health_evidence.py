"""HTTP success is not health, cold starts are not outages, and records keep their evidence."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import select

from deployguard.adapters import ProbeObservation, get_adapter
from deployguard.config.settings import get_settings
from deployguard.database import session as db
from deployguard.database.models import (
    AIProviderUsage,
    AuditLog,
    DeploymentEndpoint,
    HealthCheck,
    Incident,
    IncidentEvidence,
    Notification,
)
from deployguard.database.seed import seed_deployments, seed_policies, sync_browser_flags
from deployguard.monitoring import http_checker as checks
from deployguard.monitoring.cloud import monitor_once

URL = "https://example.onrender.com/"


@pytest.fixture
async def registry(tmp_path, monkeypatch):
    monkeypatch.setenv("DEPLOYGUARD_KILL_SWITCH", "false")
    get_settings.cache_clear()
    engine = db.get_engine(f"sqlite+aiosqlite:///{tmp_path / 'evidence.db'}")
    monkeypatch.setattr(db, "_engine", engine)
    monkeypatch.setattr(db, "_session_factory", None)
    monkeypatch.setattr("deployguard.browser.journeys.load_journeys", lambda: [])
    config = get_settings().project_root / "configs"
    await db.init_db()
    async with db.get_session() as session:
        await seed_policies(session, config / "policies.yaml")
        await seed_deployments(session, config / "deployments.yaml")
    yield config
    await engine.dispose()
    get_settings.cache_clear()


def observe(platform="render", **fields):
    obs = ProbeObservation(URL, platform, dns_resolved=True, **fields)
    return obs, get_adapter(platform).classify(obs)


class Clock:
    """Virtual time, advanced by sleeps and by each probe's own duration."""

    def __init__(self, monkeypatch, replies):
        self.now, self.timeouts, self.replies = 0.0, [], list(replies)
        monkeypatch.setattr(checks.asyncio, "sleep", self.sleep)
        monkeypatch.setattr(
            checks.asyncio, "get_running_loop", lambda: SimpleNamespace(time=lambda: self.now)
        )
        monkeypatch.setattr(checks, "probe_endpoint", self.probe)

    async def sleep(self, seconds):
        self.now += seconds

    async def probe(self, *args, timeout_seconds):
        self.timeouts.append(timeout_seconds)
        seconds, fields = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        self.now += min(seconds, timeout_seconds)
        if seconds >= timeout_seconds:
            return observe(timed_out=True)
        return observe(total_response_ms=seconds * 1000, **fields)


OK, STARTING = {"http_status": 200}, {"http_status": 503, "body_snippet": "Render: loading"}


@pytest.mark.parametrize(
    "replies, state, attempts",
    [
        # The recorded production case: a slow success that is fast on the next request.
        ([(12, OK), (0.6, OK)], "HEALTHY", ["WAKING", "DEGRADED", "HEALTHY"]),
        # Render answers at once with its starting page, which used up both old retries in 6s.
        (
            [(0.2, STARTING)] * 4 + [(0.6, OK)],
            "HEALTHY",
            ["WAKING"] * 5 + ["HEALTHY"],
        ),
        # Slow on every request is real degradation, not a cold start.
        ([(12, OK)], "DEGRADED", None),
        ([(0.4, {"http_status": 500})], "DOWN", ["WAKING", "DOWN"]),
    ],
)
async def test_cold_start_outcomes(monkeypatch, replies, state, attempts):
    clock = Clock(monkeypatch, replies)
    first, waking = observe(timed_out=True, total_response_ms=20000)
    _, result = await checks.verify_render(
        SimpleNamespace(url=URL, platform="render", expected_status=200), None, first, waking
    )
    assert result.state.value == state
    if attempts:
        assert result.evidence["attempts"] == attempts
    assert ("cold_start_ms" in result.evidence) is (state == "HEALTHY")
    assert clock.now <= checks.COLD_START_BUDGET_SECONDS


@pytest.mark.parametrize("seconds", [0.2, 60])
async def test_cold_start_is_bounded(monkeypatch, seconds):
    clock = Clock(monkeypatch, [(seconds, STARTING)])
    first, waking = observe(timed_out=True, total_response_ms=20000)
    _, result = await checks.verify_render(
        SimpleNamespace(url=URL, platform="render", expected_status=200), None, first, waking
    )
    assert result.state.value == "UNKNOWN"
    assert len(clock.timeouts) <= checks.COLD_START_MAX_PROBES
    assert clock.now <= checks.COLD_START_BUDGET_SECONDS


@pytest.mark.parametrize(
    "browser, state",
    [
        ({"rendered_ok": True, "page_state": "ready"}, "HEALTHY"),
        ({"page_state": "error_page"}, "DOWN"),
        ({"page_state": "starting"}, "WAKING"),
        ({"page_state": "blank"}, "DEGRADED"),
        ({"error": "Timeout"}, "UNKNOWN"),
        ({"rendered_ok": True, "error": "crashed"}, "UNKNOWN"),
    ],
)
async def test_http_200_needs_the_browser(registry, monkeypatch, browser, state):
    monkeypatch.setattr(
        checks, "probe_endpoint", AsyncMock(return_value=observe("vercel", http_status=200))
    )
    monkeypatch.setattr(checks, "run_smoke_test", AsyncMock(return_value=browser))
    report = await monitor_once(projects={"fixture-13"})
    assert report["states"] == {state: 1}
    assert report["browser_checks"] == 1
    async with db.get_session() as session:
        hc = await session.scalar(select(HealthCheck))
        assert hc.evidence.get("verification") == ("browser" if state == "HEALTHY" else None)


async def test_browser_crash_is_unknown(monkeypatch):
    monkeypatch.setattr(checks, "run_smoke_test", AsyncMock(side_effect=OSError("no chromium")))
    obs, cls = observe("vercel", http_status=200)
    assert (await checks.verify_page(URL, obs, cls)).state.value == "UNKNOWN"


def test_http_only_health_is_labelled():
    _, cls = observe("vercel", http_status=200)
    checks.label_unverified(cls)
    assert cls.evidence["verification"] == "http_only" and cls.confidence == 0.6


async def test_registry_flag_reaches_stored_rows(registry):
    async with db.get_session() as session:
        ep = await session.get(DeploymentEndpoint, 1)
        ep.browser_check_enabled = False
        await session.commit()
        assert await sync_browser_flags(session, registry / "deployments.yaml") == 1
        assert await sync_browser_flags(session, registry / "deployments.yaml") == 0
        assert (await session.get(DeploymentEndpoint, 1)).browser_check_enabled


async def test_incident_evidence_is_kept_once(registry, monkeypatch):
    monkeypatch.setattr(
        checks, "probe_endpoint", AsyncMock(return_value=observe("vercel", http_status=500))
    )
    for _ in range(2):
        await monitor_once(projects={"fixture-13"})
    async with db.get_session() as session:
        incident = await session.scalar(select(Incident))
        items = (await session.scalars(select(IncidentEvidence))).all()
        first = await session.scalar(select(HealthCheck).order_by(HealthCheck.id))
        assert [i.incident_id for i in items] == [incident.id]
        assert items[0].payload["health_check_id"] == first.id
        assert items[0].payload["http_status"] == 500


async def test_recovery_is_audited(registry, monkeypatch):
    from deployguard.recovery import readiness

    async def probe(url, platform, *args, **kwargs):
        obs = ProbeObservation(url, platform, dns_resolved=True, http_status=200)
        return obs, get_adapter(platform).classify(obs)

    monkeypatch.setattr(get_settings(), "dry_run", False)
    monkeypatch.setattr(checks, "probe_endpoint", probe)
    monkeypatch.setattr(
        checks, "run_smoke_test", AsyncMock(return_value={"sleep_screen_detected": True})
    )
    monkeypatch.setattr(readiness, "run_smoke_test", AsyncMock(return_value={"wake_clicked": True}))
    monkeypatch.setattr(readiness.asyncio, "sleep", AsyncMock())
    report = await monitor_once(recover=True, projects={"fixture-5"})
    assert report["recovery"] == {"unverified": 1}
    async with db.get_session() as session:
        entry = await session.scalar(select(AuditLog))
        assert entry.action == "recovery:playwright_wake_button"
        assert entry.details["outcome"] == "unverified"
        assert entry.details["post_state"] == "SLEEPING"


async def test_notification_failures_are_explained(registry, monkeypatch, caplog):
    from deployguard.notifications import dispatcher

    token = "123456789:" + "A" * 35
    monkeypatch.setattr(get_settings(), "telegram_bot_token", token)
    monkeypatch.setattr(get_settings(), "telegram_chat_id", "1")
    monkeypatch.setattr(dispatcher, "is_quiet_hours", lambda **kwargs: True)
    send = dispatcher.send_notification
    post = AsyncMock(side_effect=httpx.ConnectError(f"https://api.telegram.org/bot{token}/x"))
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    failed = await send("telegram", "critical", "t", "b", "one")
    assert failed["status"] == "failed" and failed["error"] == "ConnectError"
    assert token not in caplog.text and token not in str(failed)
    post.side_effect = None
    post.return_value = httpx.Response(401, json={"ok": False, "error_code": 401})
    assert (await send("telegram", "critical", "t", "b", "two"))["error"] == "telegram_401"
    assert (await send("telegram", "info", "t", "b", "three"))["status"] == "suppressed_quiet_hours"
    async with db.get_session() as session:
        saved = (await session.scalars(select(Notification.status).order_by(Notification.id))).all()
    assert saved == ["failed", "failed", "suppressed_quiet_hours"]


async def test_ai_limit_and_header_auth(registry, monkeypatch):
    from deployguard.intelligence.providers import diagnose_with_fallback

    settings = get_settings()
    monkeypatch.setattr(settings, "ai_provider_priority", "groq,gemini,deterministic")
    monkeypatch.setattr(settings, "groq_api_key", "groq-fixture")
    monkeypatch.setattr(settings, "gemini_api_key", "gemini-fixture")
    monkeypatch.setattr(settings, "ai_monthly_calls", 2)
    answer = {"candidates": [{"content": {"parts": [{"text": "Check the start command."}]}}]}
    request = httpx.Request("POST", "https://example.com")
    empty = {"choices": [{"message": {"content": ""}}]}
    post = AsyncMock(
        side_effect=[
            httpx.Response(200, json=empty, request=request),
            httpx.Response(200, json=answer, request=request),
        ]
    )
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    first = await diagnose_with_fallback({"state": "DOWN"})
    assert first.provider_used == "gemini"
    assert "gemini-fixture" not in str(post.await_args.args)
    assert "params" not in post.await_args.kwargs
    assert post.await_args.kwargs["headers"] == {"x-goog-api-key": "gemini-fixture"}
    assert (await diagnose_with_fallback({"state": "DOWN"})).provider_used == "deterministic"
    assert post.await_count == 2
    async with db.get_session() as session:
        used = await session.execute(
            select(AIProviderUsage.provider, AIProviderUsage.success).order_by(AIProviderUsage.id)
        )
        assert [tuple(row) for row in used] == [("groq", False), ("gemini", True)]
