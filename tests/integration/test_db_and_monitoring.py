"""Integration tests for database seeding and mocked HTTP monitoring."""

from pathlib import Path

import httpx
import pytest
from sqlalchemy import func, select

from deployguard.database.models import DeploymentEndpoint, HealthCheck, Project
from deployguard.database.seed import seed_deployments, seed_policies
from deployguard.database.session import get_engine, get_session, init_db
from deployguard.monitoring.http_checker import check_and_persist_endpoint


@pytest.mark.asyncio
async def test_seed_and_mocked_health_check(tmp_path: Path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    monkeypatch.setattr("socket.getaddrinfo", lambda *a, **kw: [(2, 1, 6, "", ("1.1.1.1", 443))])
    monkeypatch.setattr(
        "deployguard.monitoring.http_checker.check_tls_certificate",
        AsyncMock(return_value=SimpleNamespace(valid=True, days_remaining=60)),
    )
    db_path = tmp_path / "test.db"
    engine = get_engine(f"sqlite+aiosqlite:///{db_path}")
    await init_db(engine)

    from deployguard.config.settings import get_settings as settings_for_test

    root = settings_for_test().project_root
    async with get_session(engine) as session:
        p_count = await seed_policies(session, root / "configs" / "policies.yaml")
        proj_count, ep_count = await seed_deployments(
            session, root / "configs" / "deployments.yaml"
        )
        assert p_count == 6
        assert proj_count == 15
        assert ep_count == 17

        # Re-seeding must be idempotent
        proj_2, ep_2 = await seed_deployments(session, root / "configs" / "deployments.yaml")
        assert proj_2 == 0
        assert ep_2 == 0

        total_eps = await session.scalar(select(func.count(DeploymentEndpoint.id)))
        total_projs = await session.scalar(select(func.count(Project.id)))
        assert total_projs == 15
        assert total_eps == 17

        # Mocked HTTPX transport test
        ep = await session.scalar(
            select(DeploymentEndpoint).where(DeploymentEndpoint.platform == "github_pages")
        )
        assert ep is not None

        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text="<html>Portfolio OK</html>")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            hc = await check_and_persist_endpoint(session, ep, client=client)
            await session.commit()

        assert hc.classified_state == "UNKNOWN"
        assert hc.evidence["verification"] == "http_only"
        assert hc.http_status == 200
        count_hc = await session.scalar(select(func.count(HealthCheck.id)))
        assert count_hc == 1

    await engine.dispose()
