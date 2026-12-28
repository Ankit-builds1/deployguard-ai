"""Comprehensive unit tests for adapters, recovery, scheduler, notifications, RAG, and analytics."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from deployguard.adapters import ProbeObservation, get_adapter
from deployguard.analytics.reports import build_performance_report, build_uptime_report
from deployguard.config.settings import get_settings
from deployguard.database.models import (
    ApplicationState,
    DeploymentEndpoint,
    HealthCheck,
)
from deployguard.database.seed import seed_deployments, seed_policies
from deployguard.database.session import get_engine, get_session, init_db
from deployguard.intelligence.rag import retrieve_similar_incidents, seed_incident_knowledge
from deployguard.notifications.dispatcher import is_quiet_hours, send_notification
from deployguard.observability import init_tracing, render_prometheus_metrics
from deployguard.recovery.engine import build_recovery_plan, execute_project_recovery
from deployguard.scheduler.service import (
    configure_demo_readiness_window,
    get_effective_interval_minutes,
    run_scheduled_check_cycle,
)


def test_all_adapters_edge_cases():
    # Generic
    gen = get_adapter("generic")
    assert (
        gen.classify(
            ProbeObservation(
                url="https://x.com", platform="generic", dns_resolved=True, timed_out=True
            )
        ).state
        == ApplicationState.UNKNOWN
    )
    assert (
        gen.classify(
            ProbeObservation(
                url="https://x.com",
                platform="generic",
                dns_resolved=True,
                http_status=200,
                total_response_ms=9500,
            )
        ).state
        == ApplicationState.DEGRADED
    )
    assert (
        gen.classify(
            ProbeObservation(
                url="https://x.com", platform="generic", dns_resolved=True, http_status=502
            )
        ).state
        == ApplicationState.DOWN
    )

    # GitHub Pages
    ghp = get_adapter("github_pages")
    assert (
        ghp.classify(
            ProbeObservation(
                url="https://a.github.io",
                platform="github_pages",
                dns_resolved=True,
                http_status=404,
            )
        ).state
        == ApplicationState.DOWN
    )

    # Vercel
    ver = get_adapter("vercel")
    assert (
        ver.classify(
            ProbeObservation(
                url="https://a.vercel.app", platform="vercel", dns_resolved=True, http_status=402
            )
        ).state
        == ApplicationState.QUOTA_EXHAUSTED
    )
    assert (
        ver.classify(
            ProbeObservation(
                url="https://a.vercel.app", platform="vercel", dns_resolved=True, http_status=404
            )
        ).state
        == ApplicationState.DOWN
    )
    assert (
        ver.classify(
            ProbeObservation(
                url="https://a.vercel.app",
                platform="vercel",
                dns_resolved=True,
                http_status=200,
                total_response_ms=6000,
            )
        ).state
        == ApplicationState.DEGRADED
    )

    # Render
    ren = get_adapter("render")
    assert (
        ren.classify(
            ProbeObservation(
                url="https://a.onrender.com",
                platform="render",
                dns_resolved=True,
                http_status=503,
                body_snippet="service suspended quota",
            )
        ).state
        == ApplicationState.QUOTA_EXHAUSTED
    )
    assert (
        ren.classify(
            ProbeObservation(
                url="https://a.onrender.com", platform="render", dns_resolved=True, timed_out=True
            )
        ).state
        == ApplicationState.WAKING
    )

    # Streamlit
    st = get_adapter("streamlit")
    assert (
        st.classify(
            ProbeObservation(
                url="https://a.streamlit.app",
                platform="streamlit",
                dns_resolved=True,
                http_status=200,
                body_snippet="ModuleNotFoundError argh error",
            )
        ).state
        == ApplicationState.DOWN
    )

    # DNS & TLS failures
    assert (
        gen.classify(
            ProbeObservation(url="https://bad.invalid", platform="generic", dns_resolved=False)
        ).state
        == ApplicationState.DOWN
    )
    assert (
        gen.classify(
            ProbeObservation(
                url="https://bad.invalid", platform="generic", dns_resolved=True, tls_valid=False
            )
        ).state
        == ApplicationState.DOWN
    )


def test_quiet_hours_and_observability():
    # 23:30 IST = 18:00 UTC -> quiet hours
    dt_quiet = datetime(2026, 12, 13, 18, 0, tzinfo=UTC)
    assert is_quiet_hours(dt_quiet, "Asia/Kolkata") is True
    # 12:00 IST = 06:30 UTC -> active hours
    dt_day = datetime(2026, 12, 13, 6, 30, tzinfo=UTC)
    assert is_quiet_hours(dt_day, "Asia/Kolkata") is False

    tracer = init_tracing()
    assert tracer is not None
    payload, ctype = render_prometheus_metrics()
    assert b"deployguard_health_checks_total" in payload
    assert "text/plain" in ctype


@pytest.mark.asyncio
async def test_recovery_scheduler_notifications_and_rag(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "core.db"
    db_url = f"sqlite+aiosqlite:///{db_path}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    get_settings.cache_clear()

    import deployguard.database.session as sess_mod

    sess_mod._engine = None
    sess_mod._session_factory = None

    engine = get_engine()
    await init_db(engine)
    from deployguard.config.settings import get_settings as settings_for_test

    root = settings_for_test().project_root
    async with get_session(engine) as session:
        await seed_policies(session, root / "configs" / "policies.yaml")
        await seed_deployments(session, root / "configs" / "deployments.yaml")
        added_kb = await seed_incident_knowledge(session)
        assert added_kb >= 4

        docs = await retrieve_similar_incidents(session, "sleep", platform="streamlit")
        assert len(docs) >= 1

        # Mark one endpoint SLEEPING so recovery plan proposes an action
        ep = await session.get(DeploymentEndpoint, 1)
        assert ep is not None
        ep.current_state = ApplicationState.SLEEPING.value
        session.add(
            HealthCheck(
                endpoint_id=ep.id,
                http_status=200,
                dns_resolved=True,
                total_response_ms=250.0,
                classified_state="HEALTHY",
                confidence=0.95,
                evidence={},
            )
        )
        await session.commit()

    plan = await build_recovery_plan("fixture-1")
    assert plan["slug"] == "fixture-1"
    assert plan["plan"][0]["proposed_action"] == "none"
    assert plan["plan"][0]["reason"] == "not_sleeping"

    dry = await execute_project_recovery("fixture-1", dry_run=True)
    assert dry["dry_run"] is True
    assert dry["outcomes"][0]["outcome"] == "dry_run_no_action"

    # Kill switch blocks recovery and scheduler
    monkeypatch.setenv("DEPLOYGUARD_KILL_SWITCH", "true")
    get_settings.cache_clear()
    blocked = await execute_project_recovery("fixture-1", dry_run=False)
    assert blocked["status"] == "blocked"
    sched_skip = await run_scheduled_check_cycle()
    assert sched_skip["status"] == "skipped"

    monkeypatch.setenv("DEPLOYGUARD_KILL_SWITCH", "false")
    get_settings.cache_clear()

    from deployguard.registry import profile_lock

    with profile_lock():
        locked = await run_scheduled_check_cycle()
    assert locked["status"] == "skipped_locked"

    demo = await configure_demo_readiness_window("2026-12-14T10:00:00+05:30")
    assert demo["projects_scheduled"] >= 15
    interval = await get_effective_interval_minutes("render", "demo_readiness")
    assert interval == 10

    # Notifications + dedup
    n1 = await send_notification(
        channel="email",
        severity="critical",
        title="Test Alert",
        body="Body",
        dedup_key="unit-test-key",
        respect_quiet_hours=False,
    )
    assert n1["status"] == "skipped_unconfigured"
    n2 = await send_notification(
        channel="email",
        severity="critical",
        title="Test Alert",
        body="Body",
        dedup_key="unit-test-key",
        respect_quiet_hours=False,
    )
    assert n2["status"] == "skipped_unconfigured"

    up = await build_uptime_report(days=7)
    assert up["total_checks"] >= 1
    perf = await build_performance_report(days=7)
    assert perf["sample_count"] >= 1

    await engine.dispose()
    sess_mod._engine = None
    sess_mod._session_factory = None
    get_settings.cache_clear()
