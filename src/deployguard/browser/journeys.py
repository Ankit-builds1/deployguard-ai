"""Read-only user journeys that check whether an app does something, not only that it loads."""

import asyncio
import logging
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from deployguard.browser.runner import in_browser_loop
from deployguard.config.settings import get_settings
from deployguard.database.models import DeploymentEndpoint, HealthCheck, JobExecution
from deployguard.database.session import get_session
from deployguard.security.url_validator import UnsafeURLError, validate_public_url

logger = logging.getLogger(__name__)
STEP_TIMEOUT_MS = 15000
JOURNEY_SECONDS = 60
CYCLE_SECONDS = 150


class Step(BaseModel):
    """Exactly one action. Link and tab clicks are the only interactions allowed."""

    model_config = ConfigDict(extra="forbid")
    open: str | None = None
    see: str | None = None
    link: str | None = None
    tab: str | None = None

    @model_validator(mode="after")
    def one_action(self) -> "Step":
        if len(self.model_dump(exclude_none=True)) != 1:
            raise ValueError("Each step needs exactly one of open, see, link or tab")
        return self

    def describe(self) -> str:
        return " ".join(
            str(part) for part in next(iter(self.model_dump(exclude_none=True).items()))
        )


class Journey(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(pattern=r"^[a-z0-9-]{3,64}$")
    project: str
    url: str
    steps: list[Step] = Field(min_length=2, max_length=12)

    @model_validator(mode="after")
    def starts_by_opening(self) -> "Journey":
        host = urlparse(self.url).hostname
        if self.steps[0].open is None:
            raise ValueError("A journey starts with an open step")
        for step in self.steps:
            if step.open is not None and urlparse(urljoin(self.url, step.open)).hostname != host:
                raise ValueError("A journey cannot leave its own site")
        return self


def load_journeys(path: Path | None = None) -> list[Journey]:
    """Load journeys whose project and URL both match the approved registry."""
    root = get_settings().project_root / "configs"
    data = yaml.safe_load((path or root / "journeys.yaml").read_text(encoding="utf8")) or {}
    journeys = [Journey(**item) for item in data.get("journeys", [])]
    registry = yaml.safe_load((root / "deployments.yaml").read_text(encoding="utf8"))
    known = {(p["slug"], e["url"]) for p in registry["projects"] for e in p["endpoints"]}
    return [j for j in journeys if (j.project, j.url) in known]


async def walk(page: Any, journey: Journey) -> None:
    from deployguard.monitoring.http_checker import app_url

    content = journey.name == "verify-content"
    target_url = await app_url(journey.url) if content else journey.url
    host = urlparse(target_url).hostname or ""
    for step in journey.steps:
        try:
            if step.open is not None:
                response = await page.goto(
                    target_url if content else urljoin(journey.url, step.open),
                    wait_until="domcontentloaded",
                    timeout=STEP_TIMEOUT_MS * 2,
                )
                if content and host.endswith(".onrender.com"):
                    for _ in range(6):
                        if urlparse(page.url).hostname != host:
                            raise AssertionError("left_site")
                        body = (await page.inner_text("body", timeout=2500)).lower()
                        if (
                            response
                            and response.ok
                            and not any(
                                s in body
                                for s in (
                                    "loading your service",
                                    "service waking up",
                                    "service is starting",
                                )
                            )
                        ):
                            break
                        if response and response.status not in {200, 502, 503, 504}:
                            break
                        await asyncio.sleep(4)
                        response = await page.reload(wait_until="domcontentloaded", timeout=15000)
                if response is None or not response.ok:
                    raise AssertionError(f"http_{response.status if response else 'none'}")
            elif step.see is not None:
                if content and host.endswith(".streamlit.app"):
                    for _ in range(50):
                        found = False
                        for frame in page.frames:
                            if urlparse(frame.url).hostname != host:
                                continue
                            app = frame.locator('[data-testid="stAppViewContainer"]')
                            if await app.get_by_text(step.see).first.is_visible():
                                found = True
                                break
                        if found:
                            break
                        await asyncio.sleep(0.5)
                    else:
                        raise AssertionError("app_text_not_visible")
                    if urlparse(page.url).hostname != host:
                        raise AssertionError("left_site")
                    continue
                target = page.get_by_text(step.see).locator("visible=true").first
                await target.wait_for(state="visible", timeout=STEP_TIMEOUT_MS)
            else:
                role = "link" if step.link is not None else "tab"
                name = step.link or step.tab
                await page.get_by_role(role, name=name).first.click(timeout=STEP_TIMEOUT_MS)
            if urlparse(page.url).hostname != host:
                raise AssertionError("left_site")
        except Exception as exc:
            reason = str(exc) if isinstance(exc, AssertionError) else type(exc).__name__
            raise StepFailed(step.describe(), reason) from None


class StepFailed(Exception):
    def __init__(self, step: str, reason: str) -> None:
        super().__init__(step)
        self.step, self.reason = step, reason


async def _in_chromium(journey: Journey) -> None:
    from playwright.async_api import async_playwright

    async def guard(route: Any) -> None:
        if route.request.method not in {"GET", "HEAD"}:
            await route.abort()
            return
        try:
            await asyncio.to_thread(validate_public_url, route.request.url, True)
        except UnsafeURLError:
            await route.abort()
            return
        await route.continue_()

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        try:
            context = await browser.new_context(service_workers="block", accept_downloads=False)
            await context.route("**/*", guard)
            await walk(await context.new_page(), journey)
        finally:
            await browser.close()


async def run_journey(journey: Journey) -> dict[str, Any]:
    """Run one journey and store its result."""
    started, clock = datetime.now(UTC), time.perf_counter()
    result: dict[str, Any] = {
        "name": journey.name,
        "project": journey.project,
        "passed": True,
        "failed_step": None,
        "reason": None,
    }
    try:
        await in_browser_loop(
            lambda: _in_chromium(journey),
            150 if journey.name == "verify-content" else JOURNEY_SECONDS,
        )
    except StepFailed as exc:
        result.update(passed=False, failed_step=exc.step, reason=exc.reason)
    except Exception as exc:
        result.update(passed=False, failed_step="browser", reason=type(exc).__name__)
    result["duration_ms"] = round((time.perf_counter() - clock) * 1000)
    async with get_session() as session:
        session.add(
            JobExecution(
                job_name=f"journey:{journey.name}",
                mode="read_only",
                status="passed" if result["passed"] else "failed",
                started_at=started,
                finished_at=datetime.now(UTC),
                summary=result,
            )
        )
        await session.commit()
    return result


async def run_due_journeys(
    rows: list[tuple[DeploymentEndpoint, HealthCheck]],
) -> list[dict[str, Any]]:
    """Run journeys for apps that just proved healthy. A sleeping app has nothing to test."""
    healthy = {ep.url for ep, hc in rows if hc.classified_state == "HEALTHY"}
    results: list[dict[str, Any]] = []
    deadline = time.monotonic() + CYCLE_SECONDS
    for journey in load_journeys():
        if journey.url not in healthy:
            continue
        if time.monotonic() > deadline:
            logger.warning("Journey time budget used")
            break
        results.append(await run_journey(journey))
    return results
