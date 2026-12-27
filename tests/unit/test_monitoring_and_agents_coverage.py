"""Additional tests to achieve >=85% coverage on core monitoring, policy, and recovery logic."""

from pathlib import Path

import httpx
import pytest

from deployguard.agents.orchestrator import build_deployguard_graph
from deployguard.config.settings import get_settings
from deployguard.database.models import DeploymentEndpoint
from deployguard.database.seed import seed_deployments, seed_policies
from deployguard.database.session import get_engine, get_session, init_db
from deployguard.intelligence.diagnosis import diagnose_project
from deployguard.monitoring.github_discovery import infer_platform
from deployguard.monitoring.http_checker import check_all_endpoints, probe_endpoint
from deployguard.recovery.engine import execute_project_recovery


def test_infer_platform_filters_non_deployments():
    assert infer_platform("https://my-app.onrender.com/") == "render"
    assert infer_platform("https://my-app.streamlit.app/") == "streamlit"
    assert infer_platform("https://huggingface.co/spaces/u/s") == "huggingface"
    assert infer_platform("https://my-app.vercel.app/") == "vercel"
    assert infer_platform("https://user.github.io/repo/") == "github_pages"
    assert infer_platform("https://github.com/user/repo") is None
    assert infer_platform("https://arxiv.org/abs/1234.5678") is None


@pytest.mark.asyncio
async def test_probe_endpoint_mocked_variants(monkeypatch):
    monkeypatch.setattr(
        "deployguard.monitoring.http_checker.validate_public_url",
        lambda url, resolve_dns=True: type(
            "V", (), {"url": url, "hostname": "example.com", "port": 443, "scheme": "https"}
        )(),
    )
    monkeypatch.setattr(
        "deployguard.monitoring.http_checker.check_tls_certificate",
        lambda host, port: __import__("asyncio").sleep(
            0, result=type("T", (), {"valid": True, "days_remaining": 60, "error": None})()
        ),
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if "redirect" in str(request.url):
            return httpx.Response(302, headers={"location": "https://example.com/final"})
        if "timeout" in str(request.url):
            raise httpx.ReadTimeout("timed out")
        return httpx.Response(200, text="<html>OK</html>")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        obs, cls = await probe_endpoint("https://example.com/redirect", "vercel", client=client)
        assert cls.state.value == "HEALTHY"
        assert "https://example.com/final" in obs.redirect_chain

        obs_t, cls_t = await probe_endpoint("https://example.com/timeout", "render", client=client)
        assert obs_t.timed_out is True
        assert cls_t.state.value == "WAKING"


@pytest.mark.asyncio
async def test_langgraph_workflow_and_diagnosis(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "lg.db"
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

    monkeypatch.setattr(
        "deployguard.monitoring.http_checker.validate_public_url",
        lambda url, resolve_dns=True: type(
            "V", (), {"url": url, "hostname": "example.com", "port": 443, "scheme": "https"}
        )(),
    )
    monkeypatch.setattr(
        "deployguard.monitoring.http_checker.check_tls_certificate",
        lambda host, port: __import__("asyncio").sleep(
            0, result=type("T", (), {"valid": True, "days_remaining": 60, "error": None})()
        ),
    )

    async def fake_probe(url, platform, expected_status=200, client=None, **_kw):
        from deployguard.adapters import ClassificationResult, ProbeObservation
        from deployguard.database.models import ApplicationState

        obs = ProbeObservation(url=url, platform=platform, http_status=503, dns_resolved=True)
        cls = ClassificationResult(
            state=ApplicationState.SLEEPING,
            confidence=0.95,
            evidence={"marker": "mock_sleep"},
        )
        return obs, cls

    monkeypatch.setattr("deployguard.monitoring.http_checker.probe_endpoint", fake_probe)

    monkeypatch.setattr("deployguard.browser.journeys.load_journeys", lambda: [])
    monkeypatch.setattr(
        "deployguard.monitoring.http_checker.run_smoke_test",
        lambda *a, **kw: __import__("asyncio").sleep(0, result={"error": True}),
    )
    monkeypatch.setattr("socket.getaddrinfo", lambda *a, **kw: [(2, 1, 6, "", ("1.1.1.1", 443))])
    graph = build_deployguard_graph()
    out = await graph.ainvoke({"slug": "fixture-1", "dry_run": True})
    assert out["needs_recovery"] is True
    assert out["verified"] is False

    diag = await diagnose_project("fixture-1")
    assert diag["slug"] == "fixture-1"
    assert len(diag["diagnoses"]) == 1

    # Live recovery dry_run=False with mocked check_and_persist_endpoint
    async with get_session(engine) as session:
        ep = await session.get(DeploymentEndpoint, 1)
        assert ep is not None
        ep.current_state = "SLEEPING"
        await session.commit()

    rec = await execute_project_recovery("fixture-1", dry_run=False)
    assert rec["dry_run"] is False

    # Cover check_all_endpoints & run_scheduled_check_cycle happy path
    async with get_session(engine) as session:
        all_res = await check_all_endpoints(session, only_approved=True)
        assert len(all_res) == 17

    from deployguard.scheduler.service import run_scheduled_check_cycle

    cycle = await run_scheduled_check_cycle(mode="normal")
    assert cycle["checked"] == 17

    await engine.dispose()
    sess_mod._engine = None
    sess_mod._session_factory = None
    get_settings.cache_clear()
