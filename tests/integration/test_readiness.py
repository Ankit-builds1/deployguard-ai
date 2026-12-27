"""Controlled Chromium pages and isolated provider contracts."""

import os
from unittest.mock import AsyncMock

import httpx
import pytest
from playwright.async_api import async_playwright

from deployguard.browser.runner import classify_page_text, page_state, streamlit_readiness
from deployguard.config.settings import get_settings
from deployguard.intelligence import providers
from deployguard.intelligence.connectivity import check_providers
from deployguard.intelligence.providers import diagnose_with_fallback


async def test_chromium_readiness(monkeypatch):
    async with async_playwright() as pw:
        try:
            browser = await pw.chromium.launch(channel=os.getenv("TEST_BROWSER_CHANNEL"))
        except Exception as exc:
            if "Executable doesn't exist" in str(exc):
                pytest.skip("Install Playwright Chromium for this test")
            raise
        page = await browser.new_page()
        pages = {
            "sleep": "<button>Yes, get this app back up!</button>",
            "runtime_error": "<div data-testid='stException'>Error</div>",
            "ready": "<main data-testid='stAppViewContainer'>"
            "<div data-testid='stElementContainer'>Dashboard</div></main>",
        }

        async def fixture(route):
            name = route.request.url.split("/")[-1]
            await route.fulfill(content_type="text/html", body=pages.get(name, ""))

        await page.route("**/*", fixture)
        for name in pages:
            await page.goto("https://fixture.streamlit.app/" + name)
            assert await streamlit_readiness(page) == name
        documents = {
            "blank": "<div id='root'></div>",
            "ready": "<div id='root'></div><script>setTimeout(() => "
            "document.getElementById('root').textContent = 'Portfolio', 700)</script>",
            "error_page": "<h1>Application error: a client-side exception has occurred</h1>",
            "starting": "<p>Service waking up</p>",
        }
        for name, body in documents.items():
            await page.set_content(body)
            assert await page_state(page, seconds=2) == name

        from deployguard.browser import journeys

        async def site(route):
            path = route.request.url.split("/")[-1]
            body = "<a href='/about'>About</a><p>Home page</p>" if not path else "<p>About us</p>"
            await route.fulfill(content_type="text/html", body=body)

        await page.unroute("**/*")
        await page.route("**/*", site)
        monkeypatch.setattr(journeys, "STEP_TIMEOUT_MS", 1500)
        steps = [{"open": "/"}, {"see": "Home page"}, {"link": "About"}, {"see": "About us"}]
        base = {"name": "fixture", "project": "p", "url": "https://fixture.example/"}
        await journeys.walk(page, journeys.Journey(**base, steps=steps))
        steps[-1] = {"see": "Missing text"}
        with pytest.raises(journeys.StepFailed) as failed:
            await journeys.walk(page, journeys.Journey(**base, steps=steps))
        assert failed.value.step == "see Missing text"
        await browser.close()


def test_long_pages_may_mention_errors():
    assert classify_page_text("Bad gateway") == "error_page"
    assert classify_page_text("I handle runtime error reports. " * 40) == "ready"
    assert classify_page_text("", has_visual=True) == "ready"


async def test_catalogs_and_fallback(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(providers, "_calls_remaining", AsyncMock(return_value=10))
    monkeypatch.setattr(providers, "_record_call", AsyncMock())
    for field in ("nvidia_nim_api_key", "groq_api_key", "gemini_api_key"):
        monkeypatch.setattr(settings, field, "fixture")
    monkeypatch.setattr(settings, "ai_provider_priority", "nvidia_nim,groq,gemini,deterministic")

    async def catalog(self, url, **kwargs):
        if "nvidia" in url:
            return httpx.Response(200, json={"data": [{"id": settings.nvidia_nim_model}]})
        if "groq" in url:
            return httpx.Response(401)
        return httpx.Response(429)

    monkeypatch.setattr(httpx.AsyncClient, "get", catalog)
    assert await check_providers() == {
        "nvidia_nim": "listed",
        "groq": "http_401",
        "gemini": "http_429",
    }
    post = AsyncMock(side_effect=httpx.ConnectError("offline"))
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    result = await diagnose_with_fallback({"state": "DOWN", "http_status": 404})
    assert post.await_count == 3
    assert result.provider_used == "deterministic"
    assert "404" in result.probable_causes[0]
