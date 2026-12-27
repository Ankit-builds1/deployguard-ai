"""New installation tests using isolated profiles and simulated probes."""

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

from fastmcp import Client
from sqlalchemy import select
from typer.testing import CliRunner

from deployguard import registry
from deployguard.adapters import ProbeObservation, get_adapter
from deployguard.cli import app
from deployguard.config.settings import get_settings
from deployguard.database.models import (
    DeploymentEndpoint,
    JobExecution,
    MCPToolExecution,
    RecoveryAttempt,
)
from deployguard.database.session import get_session
from deployguard.mcp import server
from deployguard.monitoring import http_checker
from deployguard.observability import render_prometheus_metrics
from deployguard.scheduler.lease import cycle, usage
from deployguard.scheduler.service import tick


async def test_full_registry_and_log():
    async with Client(server.mcp) as client:
        assert (await client.call_tool("list_projects", {})).data == []
        args = {"slug": "example", "name": "Sample", "url": "demo.example.org", "confirm": True}
        assert (await client.call_tool("register_project", args)).data["platform"] == "generic"
        assert (await client.call_tool("wake_project", {"slug": "example", "dry_run": True})).data[
            "dry_run"
        ]
        assert (await client.call_tool("update_project", {"slug": "example", "remove": True})).data[
            "status"
        ] == "confirmation_required"
        await client.call_tool(
            "update_project", {"slug": "example", "remove": True, "confirm": True}
        )
        assert (await client.call_tool("list_projects", {})).data == []
    async with get_session() as session:
        rows = (await session.scalars(select(MCPToolExecution))).all()
        assert len(rows) == 6
        assert "example.org" not in str([r.arguments for r in rows])


async def test_watcher_and_manual_guards(monkeypatch):
    await registry.initialize()
    await registry.register([{"slug": "test", "url": "test.example.org"}])

    async def probe(url, platform, **kwargs):
        obs = ProbeObservation(url, platform, dns_resolved=True, http_status=200)
        return obs, get_adapter(platform).classify(obs)

    monkeypatch.setattr(http_checker, "probe_endpoint", probe)
    monkeypatch.setattr(
        http_checker, "run_smoke_test", AsyncMock(return_value={"rendered_ok": True})
    )
    monkeypatch.setattr(
        "deployguard.recovery.readiness.run_smoke_test",
        AsyncMock(return_value={"rendered_ok": True}),
    )
    monkeypatch.setattr(get_settings(), "kill_switch", True)
    assert (await server.check_all_projects())["reason"] == "kill_switch_enabled"
    monkeypatch.setattr(get_settings(), "kill_switch", False)
    await server.pause_monitoring("test")
    assert (await server.check_project_health("test"))["checked"] == 0
    assert (await tick())["status"] == "idle"
    await server.resume_monitoring("test")
    await server.schedule_demo_readiness(datetime.now(UTC).isoformat())
    assert (await tick())["checked"] == 1
    assert (await tick())["status"] == "idle"
    assert (await usage())["watcher_recent"]
    assert (
        b'deployguard_health_checks_total{platform="generic",state="HEALTHY"}'
        in render_prometheus_metrics()[0]
    )
    async with get_session() as session:
        ep = await session.scalar(select(DeploymentEndpoint))
        ep.approved = False
        await session.commit()
    assert (await server.check_project_health("test"))["checked"] == 0
    assert not (await server.list_projects())[0]["endpoints"]


async def test_expired_worker_and_pending_reservation():
    await registry.initialize()
    await registry.register([{"slug": "sample", "url": "sample.example.org"}])
    async with get_session() as session:
        old = JobExecution(
            job_name="scheduled_health_check",
            mode="manual",
            status="running",
            started_at=datetime.now(UTC) - timedelta(days=2),
        )
        attempt = RecoveryAttempt(
            endpoint_id=1,
            outcome="reserved",
            action="wake",
            idempotency_key="test",
            dry_run=False,
            policy_approved=True,
        )
        session.add_all([old, attempt])
        await session.commit()
    async with cycle("manual") as report:
        assert report.get("job_id")
        async with cycle("manual") as busy:
            assert busy["status"] == "skipped_locked"
    async with get_session() as session:
        assert (await session.get(JobExecution, old.id)).status == "expired"
        assert (await session.get(RecoveryAttempt, attempt.id)).outcome == "interrupted"


def test_command_line(tmp_path):
    runner = CliRunner()
    links = tmp_path / "batch.json"

    def run(*args):
        result = runner.invoke(app, list(args))
        assert result.exit_code == 0, (result.output, result.exception)
        return result.stdout

    run("init-db")
    batch = [
        {"slug": "one", "url": "one.example.org"},
        {"slug": "two", "url": "https://localhost/"},
    ]
    links.write_text(json.dumps(batch))
    assert runner.invoke(app, ["import-links", str(links), "--confirm"]).exit_code != 0
    batch.pop()
    links.write_text(json.dumps(batch))
    run("import-links", str(links), "--confirm")
    assert json.loads(run("status"))["cycles"] == 0
    backup = tmp_path / "test-copy.db"
    run("backup", str(backup))
    with sqlite3.connect(backup) as connection:
        assert connection.execute("SELECT slug FROM projects").fetchall() == [("one",)]
        assert (
            connection.execute("SELECT version_num FROM alembic_version").fetchone()[0]
            == "eeff289561f1"
        )
    connection.close()
    run("prune", "--confirm")
    run("install-skill", str(tmp_path / "skills"))
    assert (tmp_path / "skills/deployguard/SKILL.md").exists()


async def test_channel_selection(monkeypatch):
    from deployguard.notifications.dispatcher import active_channels

    monkeypatch.setattr(get_settings(), "alert_webhook_url", "https://example.org/notify")
    assert (await server.configure_notification_channel("webhook"))["changed"]
    assert (await server.configure_notification_channel("telegram", False))["changed"]
    assert active_channels() == ["webhook"]


async def test_old_incident_and_sample_denominator():
    from deployguard.database.models import HealthCheck, Incident

    await registry.initialize()
    await registry.register([{"slug": "site", "url": "site.example.org"}])
    async with get_session() as session:
        session.add(
            Incident(
                endpoint_id=1,
                title="Earlier outage",
                detected_state="DOWN",
                opened_at=datetime.now(UTC) - timedelta(days=40),
            )
        )
        for value in range(1, 22):
            session.add(
                HealthCheck(
                    endpoint_id=1,
                    classified_state="UNKNOWN" if value == 21 else "HEALTHY",
                    total_response_ms=value,
                    confidence=0.8,
                )
            )
        await session.commit()
    report = await server.get_reliability_report()
    assert report["incidents"]["open_now"] == 1
    assert report["samples"]["inconclusive"] == 1
    assert (
        report["healthy_pct"]
        == (await server.get_uptime_report())["observed_availability_pct"]
        == 100
    )
    assert report["response_ms"]["p95"] == (await server.get_performance_report())["p95_ms"] == 19
