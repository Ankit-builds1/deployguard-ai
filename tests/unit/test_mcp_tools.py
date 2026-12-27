"""Tests for FastMCP tool registration and execution."""

import pytest

from deployguard.mcp.server import (
    configure_notification_channel,
    get_ai_provider_status,
    get_cost_estimate,
    get_quota_status,
    list_projects,
    mcp,
    register_project,
)


@pytest.mark.asyncio
async def test_mcp_tools_registered_and_callable():
    tools = await mcp.list_tools()
    tool_names = {t.name for t in tools}
    expected = {
        "list_projects",
        "get_project",
        "register_project",
        "check_project_health",
        "check_all_projects",
        "detect_sleep",
        "plan_recovery",
        "wake_project",
        "recover_project",
        "diagnose_incident",
        "get_uptime_report",
        "get_cost_estimate",
    }
    assert expected.issubset(tool_names)

    cost = await get_cost_estimate()
    assert cost["monthly_cost_inr"] is None

    quota = await get_quota_status()
    assert quota["keep_alive_enabled"] is False

    ai_status = await get_ai_provider_status()
    assert ai_status["providers"]["deterministic"] is True


@pytest.mark.asyncio
async def test_mcp_register_requires_confirmation():
    res = await register_project(
        slug="test-app",
        name="Test App",
        url="https://example.com/",
        confirm=False,
    )
    assert res["status"] == "confirmation_required"


@pytest.mark.asyncio
async def test_mcp_registry_starts_empty():
    projects = await list_projects()
    assert projects == []


async def test_channel_tool_never_claims_a_change():
    reply = await configure_notification_channel("webhook", enabled=True)
    assert reply["configured"] is False and reply["changed"] is False
    assert "error" in await configure_notification_channel("pager")
