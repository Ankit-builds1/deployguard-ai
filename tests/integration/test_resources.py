import pytest

from deployguard.mcp.server import mcp


@pytest.mark.asyncio
async def test_mcp_resources_and_prompts():
    resources = await mcp.list_resources()
    uris = {str(r.uri) for r in resources}
    assert "deployguard://registry" in uris
    assert "deployguard://policies" in uris
    prompts = await mcp.list_prompts()
    assert any(p.name == "interview_readiness_prompt" for p in prompts)
