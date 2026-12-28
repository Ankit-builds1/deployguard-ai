"""Regression cases for the six 0.5.1 audit findings."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from deployguard.browser import measure, runner
from deployguard.insights import score
from deployguard.monitoring import http_checker as hc
from deployguard.monitoring.inventory import Inventory


@pytest.mark.parametrize("days", [None, 58])
@pytest.mark.parametrize("error", [httpx.ConnectError, httpx.ReadTimeout])
@pytest.mark.parametrize("recover", [False, True])
async def test_transport_evidence(monkeypatch, days, error, recover):
    hits = []

    def respond(req):
        hits.append(1)
        if recover and len(hits) == 2:
            return httpx.Response(200, text="Ready")
        raise error("temporary", request=req)

    monkeypatch.setattr(
        hc,
        "validate_public_url",
        lambda *a: SimpleNamespace(scheme="https", hostname="demo.example.org", port=443),
    )
    monkeypatch.setattr(
        hc,
        "check_tls_certificate",
        AsyncMock(return_value=SimpleNamespace(valid=True, days_remaining=days)),
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        obs, cls = await hc.probe_endpoint("https://demo.example.org", "generic", client=client)
    assert cls.state == ("HEALTHY" if recover else "UNKNOWN")
    assert len(hits) == cls.evidence["probe_attempts"] == (2 if recover else 3)
    if not recover:
        assert cls.confidence < 0.5 and obs.http_status is None


async def test_late_api_error(monkeypatch):
    from playwright.async_api import Route

    async def serve(route):
        if route.request.resource_type == "document":
            await route.fulfill(
                content_type="text/html",
                body="""<p>Welcome</p>
               <script>setTimeout(()=>fetch('/api/data'),4000)</script>""",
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


@pytest.mark.parametrize("signal", ["network_errors", "pending_requests"])
async def test_lab_and_monitor_agree(monkeypatch, signal):
    result = {"rendered_ok": True, signal: 1, "dependencies": ["api.example.org"]}
    monkeypatch.setattr(measure, "run_smoke_test", AsyncMock(return_value=result))
    lab = (await measure.measure("https://demo.example.org/"))["desktop"][0]
    assert lab["diagnosis"] == "network_or_browser_unverified"
    assert lab[signal] == 1 and lab["dependencies"] == result["dependencies"]
    assert (
        hc._browser_verdict(hc.ApplicationState.HEALTHY, "page_rendered", result, {}).state
        == "UNKNOWN"
    )


@pytest.mark.parametrize("state", ["SLEEPING", "DOWN", "AUTH_REQUIRED", "QUOTA_EXHAUSTED"])
def test_unavailable_cannot_score(state):
    result = score(
        SimpleNamespace(
            checked_at=datetime.now(UTC),
            classified_state=state,
            http_status=200,
            tls_valid=True,
            total_response_ms=125,
            evidence={"browser": {"marker": "sleep_screen"}},
        )
    )
    assert result["score"] == 0 and result["availability_blocked"]
    assert "runtime" not in result["criteria"] and result["coverage"] < 100


@pytest.mark.parametrize("latest", ["failure", "pending", "success"])
async def test_github_previous_success(latest):
    calls = []

    async def get(url, **kwargs):
        calls.append(url)
        if url.endswith("/repos"):
            data = [{"full_name": "demo/repo", "has_pages": False}]
        elif url.endswith("/readme"):
            return httpx.Response(404)
        elif url.endswith("/deployments"):
            data = [{"id": i, "environment": "production"} for i in (3, 2, 1)]
        elif url.endswith("3/statuses"):
            data = [{"state": latest, "environment_url": "https://new.vercel.app"}]
        elif url.endswith("2/statuses"):
            data = [
                {
                    "state": "success",
                    "environment_url": "https://old.vercel.app",
                    "created_at": "2026-01-01T00:00:00Z",
                }
            ]
        else:
            raise AssertionError(url)
        return httpx.Response(200, json=data, request=httpx.Request("GET", url))

    items = {}
    await Inventory("github", None, items, []).github(SimpleNamespace(get=get), "demo", False)
    if latest == "success":
        assert list(items) == ["https://new.vercel.app/"]
        assert "previous_success" not in next(iter(items.values()))
    else:
        assert list(items) == ["https://old.vercel.app/"]
        assert items["https://old.vercel.app/"]["previous_success"]["review_required"]
