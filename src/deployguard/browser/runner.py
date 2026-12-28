"""Playwright headless Chromium readiness and non-destructive functional checks."""

import asyncio
import re
import sys
import time
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urlparse

from deployguard.config.settings import get_settings
from deployguard.security.redaction import redact_secrets
from deployguard.security.url_validator import UnsafeURLError, validate_public_url

ERROR_MARKERS = (
    "application error",
    "runtime error",
    "internal server error",
    "bad gateway",
    "service unavailable",
    "this web service has been suspended",
    "deployment not found",
)
STARTING_MARKERS = ("loading your service", "service waking up", "service is starting")
# Provider error pages are short. A long page that merely mentions an error is real content.
ERROR_PAGE_MAX_CHARS = 600


def classify_page_text(text: str, has_visual: bool = False) -> str:
    """Describe a rendered page as ready, blank, starting or an error page."""
    body = " ".join(text.lower().split())
    if len(body) <= ERROR_PAGE_MAX_CHARS:
        if any(marker in body for marker in STARTING_MARKERS):
            return "starting"
        if any(marker in body for marker in ERROR_MARKERS):
            return "error_page"
    return "ready" if body or has_visual else "blank"


def streamlit_status_poll(target: str, request_url: str, method: str) -> bool:
    """Count open platform polls separately only after the app has rendered."""
    host = urlparse(target).hostname or ""
    r = urlparse(request_url)
    return (
        host.endswith(".streamlit.app")
        and r.hostname == host
        and r.scheme == "https"
        and r.path == "/api/v2/app/status"
        and method == "GET"
    )


def anonymous_profile_missing(target: str, request_url: str, status: int, method: str) -> bool:
    host = urlparse(target).hostname or ""
    parsed = urlparse(request_url)
    return (
        status == 404
        and method == "GET"
        and host.endswith(".streamlit.app")
        and parsed.hostname == host
        and parsed.scheme == "https"
        and parsed.path == "/api/v2/user/details"
    )


def missing_space_avatar(target: str, request_url: str, status: int, method: str) -> bool:
    r = urlparse(request_url)
    return (
        status == 404
        and method == "GET"
        and (urlparse(target).hostname or "").endswith(".hf.space")
        and r.hostname == "huggingface.co"
        and r.scheme == "https"
        and bool(re.fullmatch(r"/api/organizations/[\w.-]+/avatar", r.path))
    )


def platform_event_denied(target: str, request_url: str, status: int, method: str) -> bool:
    host = urlparse(target).hostname or ""
    r = urlparse(request_url)
    return (
        host.endswith(".streamlit.app")
        and r.hostname == host
        and r.scheme == "https"
        and r.path == "/api/v1/app/event/open"
        and method == "POST"
        and status == 403
    )


async def page_state(page: Any, seconds: float = 12.0) -> str:
    """Give client-rendered apps a bounded time to draw something visible."""
    state = "blank"
    for _ in range(max(1, int(seconds / 0.5))):
        text = await page.inner_text("body")
        visual = await page.locator("img:visible, canvas:visible, svg:visible").count()
        state = classify_page_text(text, bool(visual))
        if state != "blank":
            break
        await asyncio.sleep(0.5)
    return state


async def in_browser_loop[T](job: Callable[[], Awaitable[T]], seconds: float) -> T:
    """Run a bounded browser job on a loop that can start Chromium.

    Embedded clients can supply a Windows Selector loop that cannot start Chromium.
    """

    async def bounded() -> T:
        async with asyncio.timeout(seconds):
            return await job()

    if sys.platform == "win32" and isinstance(
        asyncio.get_running_loop(), asyncio.SelectorEventLoop
    ):
        return await asyncio.to_thread(lambda: asyncio.run(bounded()))
    return await bounded()


async def run_smoke_test(
    url: str,
    scenario_name: str = "default",
    click_wake_if_sleeping: bool = False,
) -> dict[str, Any]:
    """Check public deployment readiness in Chromium."""
    return await in_browser_loop(
        lambda: _smoke_test(url, scenario_name, click_wake_if_sleeping), 120
    )


async def _smoke_test(url: str, scenario_name: str, click_wake_if_sleeping: bool) -> dict[str, Any]:
    try:
        validate_public_url(url, resolve_dns=True)
    except UnsafeURLError as exc:
        return {"url": url, "rendered_ok": False, "error": str(exc)}

    settings = get_settings()
    screenshots_dir = settings.project_root / "artifacts" / "screenshots"
    screenshots_dir.mkdir(parents=True, exist_ok=True)
    host_slug = (urlparse(url).hostname or "site").replace(".", "_")
    screenshot_path = screenshots_dir / f"{host_slug}_{int(time.time())}.png"

    start = time.perf_counter()
    console_errors: list[str] = []
    sleep_detected = False
    rendered_ok = False
    request_errors: list[dict] = []
    wake_clicked = False
    runtime_error = False
    seen = ""
    # These scenarios run unattended, so they keep evidence but never screenshots.
    public_page = scenario_name in {"demo", "page_ready", "links", "lab_mobile", "lab_desktop"}

    try:
        from playwright.async_api import async_playwright

        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            context = await browser.new_context(
                viewport={"width": 390, "height": 844}
                if scenario_name == "lab_mobile"
                else {"width": 1280, "height": 800},
                service_workers="block",
                accept_downloads=False,
            )

            async def guard(route: Any) -> None:
                try:
                    await asyncio.to_thread(validate_public_url, route.request.url, True)
                except UnsafeURLError:
                    await route.abort()
                    return
                await route.continue_()

            await context.route("**/*", guard)
            lab = scenario_name in {"lab_mobile", "lab_desktop"}
            if lab:
                from deployguard.browser.measure import METRICS, OBSERVER

                await context.add_init_script("(" + OBSERVER + ")()")
            page = await context.new_page()
            failures = {"page_errors": 0, "api_errors": 0, "anonymous_profile_404": 0}

            def page_error(_):
                failures["page_errors"] += 1

            assets: list[str] = []
            dependencies: list[str] = []

            pending = set()

            def is_analytics(request):
                return urlparse(request.url).hostname in {
                    "cdn.segment.com",
                    "www.google-analytics.com",
                    "api.segment.io",
                    "www.googletagmanager.com",
                }

            last_fetch = 0.0

            def started(request):
                nonlocal last_fetch
                if request.resource_type in {"xhr", "fetch"} and not is_analytics(request):
                    pending.add(request)
                    last_fetch = time.monotonic()

            page.on("request", started)
            page.on("requestfinished", pending.discard)

            def telemetry(request):
                if is_analytics(request):
                    failures["analytics_errors"] += 1
                    return True
                return False

            def api_error(request, status=0):
                parsed = urlparse(request.url)
                host = parsed.hostname or ""
                if not host:
                    return
                if len(request_errors) < 12:
                    request_errors.append(
                        {"host": host, "status": status, "type": request.resource_type}
                    )
                if request.resource_type in {"xhr", "fetch", "eventsource"}:
                    failures["api_errors"] += 1
                    if host not in dependencies and len(dependencies) < 20:
                        dependencies.append(host)
                elif request.resource_type in {"script", "stylesheet"} and len(assets) < 10:
                    if status in (404, 410):
                        failures["missing_assets"] += 1
                    assets.append(redact_secrets(host + parsed.path[:180]))

            page.on("pageerror", page_error)

            def network_failure(request):
                pending.discard(request)
                if telemetry(request):
                    return
                if request.failure == "net::ERR_ABORTED":
                    failures["cancelled"] += 1
                    return
                if request.resource_type in {"xhr", "fetch", "eventsource"}:
                    failures["network_errors"] += 1
                    host = urlparse(request.url).hostname
                    if host and host not in dependencies and len(dependencies) < 20:
                        dependencies.append(host)
                else:
                    api_error(request)

            page.on("requestfailed", network_failure)

            def response_error(response):
                if response.status < 400:
                    return
                request = response.request
                if telemetry(request):
                    return
                if missing_space_avatar(url, request.url, response.status, request.method):
                    failures["avatar_404"] += 1
                    return
                if request.resource_type in {"xhr", "fetch"} and anonymous_profile_missing(
                    url, request.url, response.status, request.method
                ):
                    failures["anonymous_profile_404"] += 1
                elif request.resource_type in {"xhr", "fetch"} and platform_event_denied(
                    url, request.url, response.status, request.method
                ):
                    failures["platform_event_403"] += 1
                else:
                    api_error(request, response.status)

            page.on("response", response_error)
            page.on(
                "console",
                lambda msg: (
                    console_errors.append(redact_secrets(msg.text)) if msg.type == "error" else None
                ),
            )

            framework = "generic"
            for _attempt in range(3):
                pending.clear()
                request_errors.clear()
                failures.update(avatar_404=0, missing_assets=0, cancelled=0, analytics_errors=0)
                assets.clear()
                dependencies.clear()
                failures.update(
                    network_errors=0,
                    platform_event_403=0,
                    page_errors=0,
                    api_errors=0,
                    anonymous_profile_404=0,
                )
                try:
                    response = await page.goto(url, wait_until="domcontentloaded", timeout=25000)
                except Exception as exc:
                    if click_wake_if_sleeping or _attempt == 2 or "net::ERR_" not in str(exc):
                        raise
                    await asyncio.sleep(0.5)
                    continue
                # Allow delayed startup calls, then give in-flight fetches a bounded grace period.
                await page.wait_for_timeout(10000)
                for _ in range(30):
                    if not pending and time.monotonic() - last_fetch >= 1.0:
                        break
                    await page.wait_for_timeout(100)
                # A first-load WebAssembly runtime can be larger than the rest of the page.
                if _attempt == 0 and not click_wake_if_sleeping:
                    for _ in range(60):
                        if not any(
                            urlparse(req.url).path.lower().endswith(".wasm") for req in pending
                        ):
                            break
                        await page.wait_for_timeout(250)
                if (not assets and not failures["network_errors"]) or click_wake_if_sleeping:
                    break
            if (
                scenario_name == "streamlit_default"
                or await page.locator(
                    '[data-testid="stApp"],[data-testid="stAppViewContainer"],[data-testid="stException"]'
                ).count()
            ):
                framework = "streamlit"
                outcome = await streamlit_readiness(page)
                runtime_error = outcome == "runtime_error"
                sleep_detected = outcome == "sleep"
                seen = "ready" if outcome == "ready" else outcome
                rendered_ok = (
                    outcome == "ready"
                    and response is not None
                    and response.ok
                    and urlparse(page.url).hostname == urlparse(url).hostname
                )
            elif await page.locator("gradio-app,.gradio-container").count():
                framework = "gradio"
                seen = "unverified"
                for _ in range(40):
                    if await page.locator(
                        ".gradio-container :is(button,input,textarea,.prose,img,canvas):visible"
                    ).count():
                        seen = await page_state(page, 1)
                        break
                    await asyncio.sleep(0.5)
            elif public_page:
                seen = await page_state(page)
            links = []
            if scenario_name == "links":
                for frame in page.frames:
                    if frame == page.main_frame or (urlparse(frame.url).hostname or "").endswith(
                        ".streamlit.app"
                    ):
                        links.extend(
                            await frame.locator("a[href]").evaluate_all(
                                "nodes => nodes.slice(0,500).map(n=>n.href)"
                            )
                        )
            body_text = (await page.inner_text("body")).lower()
            if (
                "this app has gone to sleep" in body_text
                or "yes, get this app back up" in body_text
            ):
                sleep_detected = True
                if (
                    click_wake_if_sleeping
                    and not settings.kill_switch
                    and not settings.dry_run
                    and urlparse(page.url).hostname == urlparse(url).hostname
                    and (urlparse(url).hostname or "").endswith(".streamlit.app")
                ):
                    btn = page.get_by_role("button", name="Yes, get this app back up!", exact=True)
                    if await btn.count() > 0:
                        await btn.first.click()
                        wake_clicked = True
                        await page.wait_for_timeout(5000)

            if framework != "streamlit":
                if not public_page:
                    await page.screenshot(path=str(screenshot_path), full_page=False)
                rendered_ok = bool(body_text.strip()) and not sleep_detected
                if public_page:
                    rendered_ok = (
                        seen == "ready"
                        and not sleep_detected
                        and response is not None
                        and response.ok
                        and urlparse(page.url).hostname == urlparse(url).hostname
                    )
            rendered_ok = rendered_ok and not sleep_detected
            metrics = await page.evaluate(METRICS) if lab else None
            polls = sum(
                streamlit_status_poll(url, req.url, req.method)
                for req in pending
                if framework == "streamlit" and rendered_ok
            )
            failures["open_status_polls"] = polls
            failures["pending_requests"] = len(pending) - polls
            page.remove_listener("requestfailed", network_failure)
            page.remove_listener("response", response_error)
            await context.close()
            await browser.close()
    except Exception as exc:
        return {
            "url": url,
            "scenario_name": scenario_name,
            "rendered_ok": False,
            "sleep_screen_detected": sleep_detected,
            "console_errors": console_errors,
            "error": redact_secrets(str(exc)),
            "duration_ms": round((time.perf_counter() - start) * 1000.0, 2),
        }

    return {
        "url": url,
        "scenario_name": scenario_name,
        **failures,
        "request_errors": request_errors,
        "metrics": metrics,
        "framework": framework,
        "asset_failures": assets,
        "dependencies": dependencies,
        "attempts": _attempt + 1,
        "links": links,
        "app_http_status": response.status if response else None,
        "rendered_ok": rendered_ok,
        "sleep_screen_detected": sleep_detected,
        "wake_clicked": wake_clicked,
        "runtime_error": runtime_error,
        "page_state": seen or None,
        "console_errors": console_errors[:20],
        "screenshot_path": str(screenshot_path)
        if scenario_name != "streamlit_default" and not public_page
        else None,
        "duration_ms": round((time.perf_counter() - start) * 1000.0, 2),
    }


async def streamlit_readiness(page: Any) -> str:
    """Wait for visible app content, including Streamlit's embedded app frame."""
    for _ in range(24):
        ready = False
        for frame in page.frames:
            host = urlparse(frame.url).hostname or ""
            if frame != page.main_frame and not host.endswith(".streamlit.app"):
                continue
            text = (await frame.locator("body").inner_text(timeout=1500)).lower()
            if "this app has gone to sleep" in text or "yes, get this app back up" in text:
                return "sleep"
            if await frame.locator('[data-testid="stException"]').first.is_visible() or any(
                marker in text
                for marker in (
                    "this app has encountered an error",
                    "modulenotfounderror",
                    "traceback (most recent call last)",
                    "error running app",
                )
            ):
                return "runtime_error"
            widget = frame.locator(
                '[data-testid="stAppViewContainer"] [data-testid="stElementContainer"]:visible, '
                '[data-testid="stAppViewContainer"] .element-container:visible'
            )
            if text.strip() and await widget.count():
                ready = True
        if ready:
            return "ready"
        await asyncio.sleep(0.5)
    return "unverified"
