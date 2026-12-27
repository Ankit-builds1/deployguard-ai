"""Admin MCP access and redirect-safe link checks."""

import httpx
import pytest

from deployguard.mcp.server import http_auth, wake_project
from deployguard.monitoring import links


def test_admin_http_needs_a_token_off_loopback():
    with pytest.raises(RuntimeError):
        http_auth("127.0.0.1", None)
    with pytest.raises(RuntimeError):
        http_auth("0.0.0.0", "a-long-random-token")
    for token in (None, "", "change-me-mcp-token"):
        with pytest.raises(RuntimeError, match="MCP_AUTH_TOKEN"):
            http_auth("0.0.0.0", token)


async def test_admin_token_is_checked():
    verifier = http_auth("127.0.0.1", "a-long-random-token")
    assert await verifier.verify_token("a-long-random-token")
    assert await verifier.verify_token("wrong") is None


async def test_wake_requires_confirmation():
    assert (await wake_project("fixture-13"))["status"] == "confirmation_required"


async def test_link_check_never_follows_a_private_redirect(monkeypatch):
    requested = []
    page = (
        '<a href="/ok">a</a><a href="/gone">b</a><a href="/trap">c</a><a href="#top">d</a>'
        '<img src="/logo.png"><a href="mailto:a@example.com">e</a><a href="/members">f</a>'
    )

    def handler(request):
        requested.append(str(request.url))
        path = request.url.path
        if path == "/":
            return httpx.Response(200, html=page)
        if path == "/trap":
            return httpx.Response(302, headers={"location": "http://169.254.169.254/latest"})
        return httpx.Response({"/gone": 404, "/members": 403}.get(path, 200))

    real, client = links.validate_public_url, httpx.AsyncClient
    monkeypatch.setattr(links, "validate_public_url", lambda url, dns: real(url, False))
    monkeypatch.setattr(
        links.httpx,
        "AsyncClient",
        lambda **kw: client(transport=httpx.MockTransport(handler), **kw),
    )
    report = await links.check_page_links("https://example.com/")
    assert report["links_checked"] == 5 and report["ok"] is False
    assert {(b["link"], b["problem"]) for b in report["broken"]} == {
        ("https://example.com/gone", "http_404"),
        ("https://example.com/trap", "blocked_or_unresolvable"),
    }
    assert report["unverified"][0]["problem"] == "unverified_http_403"
    assert not any("169.254" in url for url in requested)
    blocked = await links.check_page_links("http://169.254.169.254/")
    assert blocked["ok"] is False and "Blocked" in blocked["error"]
