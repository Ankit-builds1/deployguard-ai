"""Asynchronous, SSRF-safe HTTP health monitoring engine."""

import asyncio
import re
import time
from datetime import UTC, datetime
from urllib.parse import urlparse

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from deployguard import __version__
from deployguard.adapters import ClassificationResult, ProbeObservation, get_adapter
from deployguard.adapters.render import SLOW_SUCCESS
from deployguard.browser.runner import in_browser_loop, run_smoke_test
from deployguard.config.settings import get_settings
from deployguard.database.models import (
    ApplicationState,
    BrowserCheck,
    DeploymentEndpoint,
    HealthCheck,
    MonitoringSchedule,
    PlatformPolicy,
    Project,
)
from deployguard.monitoring.tls_checker import check_tls_certificate
from deployguard.security.redaction import redact_secrets
from deployguard.security.url_validator import UnsafeURLError, validate_public_url


def _extract_hf_space_id(url: str) -> str | None:
    parsed = urlparse(url)
    if parsed.hostname == "huggingface.co":
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) >= 3 and parts[0] == "spaces":
            return f"{parts[1]}/{parts[2]}"
    return None


async def _fetch_hf_space_stage(
    client: httpx.AsyncClient, space_id: str, hf_token: str | None = None
) -> dict:
    headers = {}
    if hf_token and "placeholder" not in hf_token:
        headers["Authorization"] = f"Bearer {hf_token}"
    try:
        resp = await client.get(
            f"https://huggingface.co/api/spaces/{space_id}",
            headers=headers,
            timeout=10.0,
        )
        if resp.status_code == 200:
            data = resp.json()
            runtime = data.get("runtime", {}) or {}
            return {
                "stage": runtime.get("stage"),
                "runtime_error": redact_secrets(str(runtime.get("errorMessage") or ""))[:500],
                "hardware": (runtime.get("hardware") or {}).get("current"),
                "requested": (runtime.get("hardware") or {}).get("requested"),
                "host": data.get("host") or data.get("subdomain"),
                "id": data.get("id"),
            }
    except (httpx.HTTPError, OSError, ValueError, AttributeError):
        return {}
    return {}


async def probe_endpoint(
    url: str,
    platform: str,
    expected_status: int = 200,
    client: httpx.AsyncClient | None = None,
    timeout_seconds: float | None = None,
    max_response_bytes: int | None = None,
) -> tuple[ProbeObservation, ClassificationResult]:
    for attempt in range(3):
        obs, cls = await _probe(
            url, platform, expected_status, client, timeout_seconds, max_response_bytes
        )
        slow = (
            platform == "vercel"
            and obs.http_status == expected_status
            and (obs.total_response_ms or 0) > 5000
        )
        if (
            not obs.dns_resolved
            or (obs.timed_out and platform == "render")
            or (obs.redirect_chain and not (obs.timed_out or obs.network_failure))
            or (obs.http_status is not None and (not slow or attempt))
        ):
            break
        if attempt < 2:
            await asyncio.sleep(0.2 * (attempt + 1))
    if (
        obs.http_status is None
        and obs.dns_resolved
        and not (obs.timed_out and platform == "render")
        and not (
            obs.tls_valid is False
            and obs.tls_days_remaining is not None
            and obs.tls_days_remaining < 0
        )
    ):
        cls = ClassificationResult(
            ApplicationState.UNKNOWN,
            0.25,
            {
                "reason": "timeout_unverified" if obs.timed_out else "network_unverified",
                "error": obs.error_message,
            },
        )
    cls.evidence["probe_attempts"] = attempt + 1
    return obs, cls


async def _probe(
    url: str,
    platform: str,
    expected_status: int = 200,
    client: httpx.AsyncClient | None = None,
    timeout_seconds: float | None = None,
    max_response_bytes: int | None = None,
) -> tuple[ProbeObservation, ClassificationResult]:
    """Probe a single public deployment URL safely and classify its state."""
    settings = get_settings()
    timeout = timeout_seconds or settings.http_timeout_seconds
    max_bytes = max_response_bytes or settings.max_response_bytes

    obs = ProbeObservation(url=url, platform=platform, expected_status=expected_status)

    try:
        validated = await asyncio.to_thread(validate_public_url, url, True)
        obs.dns_resolved = True
    except UnsafeURLError as exc:
        obs.dns_resolved = False
        obs.error_message = str(exc)
        return obs, ClassificationResult(
            ApplicationState.UNKNOWN,
            0.25,
            {"reason": "dns_or_policy_unverified", "error": str(exc)},
        )

    if validated.scheme == "https":
        tls_info = await check_tls_certificate(validated.hostname, validated.port)
        obs.tls_valid = tls_info.valid
        obs.tls_days_remaining = tls_info.days_remaining
        if not tls_info.valid and tls_info.error:
            obs.error_message = f"TLS error: {tls_info.error}"

    owns_client = client is None
    if client is None:
        client = httpx.AsyncClient(
            follow_redirects=False,
            timeout=httpx.Timeout(timeout),
            headers={"User-Agent": f"WakeQuill/{__version__}"},
        )

    try:
        current_url = url
        network_ms = 0.0
        hop_start = time.perf_counter()
        response: httpx.Response | None = None

        async def trace(event: str, info: dict) -> None:
            # Exclude connection-pool wait and local TCP/TLS setup from transfer samples.
            nonlocal hop_start
            if event.endswith(".send_request_headers.started"):
                hop_start = time.perf_counter()

        # Manually follow up to 5 redirects, validating each hop for SSRF
        for _ in range(5):
            hop_start = time.perf_counter()
            async with client.stream(
                "GET", current_url, timeout=timeout, extensions={"trace": trace}
            ) as resp:
                ttfb_ms = (time.perf_counter() - hop_start) * 1000.0
                if resp.is_redirect and "location" in resp.headers:
                    network_ms += ttfb_ms
                    next_url = (
                        str(resp.next_request.url)
                        if resp.next_request
                        else resp.headers["location"]
                    )
                    obs.redirect_chain.append(next_url.split("?")[0].split("#")[0])
                    await asyncio.to_thread(validate_public_url, next_url, True)
                    current_url = next_url
                    continue

                chunks: list[bytes] = []
                total_read = 0
                async for chunk in resp.aiter_bytes(chunk_size=65536):
                    chunks.append(chunk[: max_bytes - total_read])
                    total_read += len(chunk)
                    if total_read >= max_bytes:
                        break
                network_ms += (time.perf_counter() - hop_start) * 1000
                body_text = b"".join(chunks).decode("utf-8", errors="replace")
                obs.http_status = resp.status_code
                obs.headers = {k.lower(): v for k, v in resp.headers.items()}
                obs.body_snippet = body_text[:4096]
                obs.ttfb_ms = round(ttfb_ms, 2)
                response = resp
                break

        obs.total_response_ms = round(network_ms, 2)
        if response is None and obs.http_status is None:
            obs.error_message = "Too many redirects"

        if platform == "huggingface":
            space_id = _extract_hf_space_id(url)
            if space_id:
                obs.platform_api_data = await _fetch_hf_space_stage(
                    client,
                    space_id,
                    None,
                )

    except httpx.TimeoutException as exc:
        obs.timed_out = True
        obs.total_response_ms = round(network_ms + (time.perf_counter() - hop_start) * 1000, 2)
        obs.error_message = redact_secrets(f"Timeout: {exc}")
    except (httpx.NetworkError, httpx.RemoteProtocolError) as exc:
        obs.network_failure = True
        obs.error_message = redact_secrets(str(exc))
    except UnsafeURLError as exc:
        obs.error_message = f"Blocked redirect target: {exc}"
    except Exception as exc:
        obs.error_message = redact_secrets(str(exc))
    finally:
        if owns_client:
            await client.aclose()

    adapter = get_adapter(platform)
    classification = adapter.classify(obs)
    if obs.platform_api_data.get("runtime_error"):
        classification.evidence["runtime_error"] = obs.platform_api_data["runtime_error"]
    return obs, classification


RENDERED_MARKERS = {"visible_widget", "page_rendered"}
COLD_START_BUDGET_SECONDS = 150.0
COLD_START_MAX_PROBES = 7


def browser_scenario(platform: str) -> str:
    return "streamlit_default" if platform == "streamlit" else "page_ready"


def space_url(host: str | None) -> str | None:
    host = (host or "").lower().removeprefix("https://").rstrip("/")
    if "." not in host:
        host += ".hf.space"
    return "https://" + host + "/" if re.fullmatch(r"[a-z0-9][a-z0-9-]*\.hf\.space", host) else None


async def app_url(url: str) -> str:
    space = _extract_hf_space_id(url)
    if not space:
        return url
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", space):
        raise ValueError("Invalid Space identifier")
    async with httpx.AsyncClient(follow_redirects=False) as client:
        data = await _fetch_hf_space_stage(client, space)
    target = space_url(data.get("host"))
    if not target:
        raise ValueError("No verified public Space host")
    return target


def needs_browser(ep: DeploymentEndpoint, cls: ClassificationResult) -> bool:
    """An HTTP success is only a candidate for HEALTHY. Running Spaces also need a browser."""
    if ep.platform == "huggingface":
        return cls.evidence.get("hf_stage") in {"RUNNING", "RUNNING_BUILDING"}
    if ep.platform == "render" and cls.evidence.get("note") == SLOW_SUCCESS:
        return True
    if ep.platform == "streamlit":
        return cls.evidence.get("reason") == "browser_required"
    if (
        ep.platform == "vercel"
        and cls.evidence.get("http_status") == 200
        and (cls.evidence.get("total_response_ms") or 0) > 5000
    ):
        return True
    return cls.state == ApplicationState.HEALTHY


def label_unverified(cls: ClassificationResult) -> None:
    """Record what a HEALTHY verdict rests on, and lower confidence for HTTP-only evidence."""
    if cls.state != ApplicationState.HEALTHY or "verification" in cls.evidence:
        return
    if cls.evidence.get("hf_stage"):
        cls.evidence["verification"] = "provider_runtime"
    else:
        cls.state = ApplicationState.UNKNOWN
        cls.evidence["verification"] = "http_only"
        cls.confidence = min(cls.confidence, 0.6)


def is_cold_start(cls: ClassificationResult) -> bool:
    """A slow first success on Render is a finished cold start, not a degraded service."""
    return cls.state == ApplicationState.WAKING or cls.evidence.get("note") == SLOW_SUCCESS


async def check_and_persist_endpoint(
    session: AsyncSession,
    endpoint: DeploymentEndpoint,
    client: httpx.AsyncClient | None = None,
    verify_browser: bool = False,
) -> HealthCheck:
    """Run a health check on an endpoint and persist the result."""
    obs, result = await probe_endpoint(
        url=endpoint.url,
        platform=endpoint.platform,
        expected_status=endpoint.expected_status,
        client=client,
    )

    if verify_browser and needs_browser(endpoint, result):
        result = await verify_in_browser(endpoint, obs, result)
    label_unverified(result)
    now = datetime.now(UTC)
    if "browser" in result.evidence:
        session.add(
            BrowserCheck(
                endpoint_id=endpoint.id,
                checked_at=now,
                scenario_name=browser_scenario(endpoint.platform),
                rendered_ok=result.evidence["browser"]["marker"] in RENDERED_MARKERS,
                sleep_screen_detected=result.state == ApplicationState.SLEEPING,
                duration_ms=result.evidence["browser"].get("duration_ms"),
                details=result.evidence["browser"],
            )
        )
    hc = HealthCheck(
        endpoint_id=endpoint.id,
        checked_at=now,
        http_status=obs.http_status,
        dns_resolved=obs.dns_resolved,
        connect_latency_ms=obs.connect_latency_ms,
        ttfb_ms=obs.ttfb_ms,
        total_response_ms=obs.total_response_ms,
        cold_start_ms=result.evidence.get("cold_start_ms"),
        redirect_chain=obs.redirect_chain,
        tls_valid=obs.tls_valid,
        tls_days_remaining=obs.tls_days_remaining,
        classified_state=result.state.value,
        confidence=result.confidence,
        evidence=result.evidence,
        error_message=obs.error_message,
    )
    session.add(hc)

    endpoint.current_state = result.state.value
    endpoint.state_confidence = result.confidence
    endpoint.last_checked_at = now
    if result.state == ApplicationState.HEALTHY:
        endpoint.last_healthy_at = now
        endpoint.consecutive_failures = 0
    elif result.state in {ApplicationState.DOWN, ApplicationState.DEGRADED}:
        endpoint.consecutive_failures += 1

    await session.flush()
    return hc


async def due_endpoints(session, endpoints):
    from datetime import timedelta

    policies = {p.platform: p for p in (await session.scalars(select(PlatformPolicy))).all()}

    # An operator interval can slow a project down, never below the platform minimum.
    intervals = {
        s.project_id: s.interval_minutes * (2 if s.mode == "cost_saving" else 1)
        for s in (
            await session.scalars(
                select(MonitoringSchedule).where(MonitoringSchedule.enabled.is_(True))
            )
        ).all()
    }

    def due(ep: DeploymentEndpoint) -> bool:
        policy = policies.get(ep.platform)
        if not policy:
            return False
        if not ep.last_checked_at:
            return True
        minimum = max(policy.min_check_interval_minutes, intervals.get(ep.project_id, 0))
        if ep.current_state in {"RATE_LIMITED", "QUOTA_EXHAUSTED"}:
            minimum = max(minimum, 1440)
        return ep.last_checked_at.replace(tzinfo=UTC) + timedelta(minutes=minimum) <= datetime.now(
            UTC
        )

    return [ep for ep in endpoints if due(ep)]


async def check_all_endpoints(
    session: AsyncSession,
    max_concurrency: int | None = None,
    only_approved: bool = True,
    verify: bool = False,
    scheduled: bool = False,
    projects: set[str] | None = None,
) -> list[tuple[DeploymentEndpoint, HealthCheck]]:
    """Concurrently check all enabled endpoints with bounded concurrency."""
    settings = get_settings()
    limit = max_concurrency or settings.max_concurrency
    stmt = (
        select(DeploymentEndpoint)
        .join(Project)
        .where(DeploymentEndpoint.enabled.is_(True), Project.enabled.is_(True))
    )
    if only_approved:
        stmt = stmt.where(DeploymentEndpoint.approved.is_(True), Project.approved.is_(True))
    if projects:
        stmt = stmt.where(Project.slug.in_(projects))
        found = set((await session.scalars(stmt.with_only_columns(Project.slug))).all())
        if found != projects:
            raise ValueError("Unknown, unapproved or disabled demo project")
    endpoints = list((await session.scalars(stmt)).all())

    from deployguard.registry import options

    if verify and len(endpoints) > (await options(session))["limit"]:
        raise RuntimeError("Approved registry exceeds cycle budget")
    if scheduled:
        endpoints = await due_endpoints(session, endpoints)

    render_policy = await session.scalar(
        select(PlatformPolicy).where(PlatformPolicy.platform == "render")
    )
    retry = bool(
        verify
        and not settings.kill_switch
        and render_policy
        and "recheck_readiness" in render_policy.supported_recovery_methods
    )

    semaphore = asyncio.Semaphore(limit)
    browsers = asyncio.Semaphore(2)
    results: list[tuple[DeploymentEndpoint, ProbeObservation, ClassificationResult]] = []

    async with httpx.AsyncClient(
        follow_redirects=False,
        timeout=httpx.Timeout(settings.http_timeout_seconds),
        headers={"User-Agent": f"WakeQuill/{__version__}"},
    ) as client:

        async def _worker(ep: DeploymentEndpoint) -> None:
            async with semaphore:
                obs, cls = await probe_endpoint(
                    url=ep.url,
                    platform=ep.platform,
                    expected_status=ep.expected_status,
                    client=client,
                )
                if retry and ep.platform == "render" and is_cold_start(cls):
                    obs, cls = await verify_render(ep, client, obs, cls)
                if verify and needs_browser(ep, cls):
                    async with browsers:
                        cls = await verify_in_browser(ep, obs, cls)
                label_unverified(cls)
                results.append((ep, obs, cls))

        await asyncio.gather(*(_worker(ep) for ep in endpoints))

    persisted: list[tuple[DeploymentEndpoint, HealthCheck]] = []
    now = datetime.now(UTC)
    for ep, obs, cls in results:
        hc = HealthCheck(
            endpoint_id=ep.id,
            checked_at=now,
            http_status=obs.http_status,
            dns_resolved=obs.dns_resolved,
            connect_latency_ms=obs.connect_latency_ms,
            ttfb_ms=obs.ttfb_ms,
            total_response_ms=obs.total_response_ms,
            cold_start_ms=cls.evidence.get("cold_start_ms"),
            redirect_chain=obs.redirect_chain,
            tls_valid=obs.tls_valid,
            tls_days_remaining=obs.tls_days_remaining,
            classified_state=cls.state.value,
            confidence=cls.confidence,
            evidence=cls.evidence,
            error_message=obs.error_message,
        )
        session.add(hc)
        ep.current_state = cls.state.value
        ep.state_confidence = cls.confidence
        ep.last_checked_at = now
        if cls.state == ApplicationState.HEALTHY:
            ep.last_healthy_at = now
            ep.consecutive_failures = 0
        elif cls.state in {ApplicationState.DOWN, ApplicationState.DEGRADED}:
            ep.consecutive_failures += 1
        if "browser" in cls.evidence:
            evidence = cls.evidence["browser"]
            session.add(
                BrowserCheck(
                    endpoint_id=ep.id,
                    scenario_name=browser_scenario(ep.platform),
                    checked_at=now,
                    rendered_ok=evidence["marker"] in RENDERED_MARKERS,
                    sleep_screen_detected=cls.state == ApplicationState.SLEEPING,
                    duration_ms=evidence.get("duration_ms"),
                    details=evidence,
                )
            )
        persisted.append((ep, hc))

    await session.commit()
    return persisted


async def _browse(url: str, scenario: str) -> dict:
    try:
        return await in_browser_loop(lambda: run_smoke_test(url, scenario_name=scenario), 48)
    except Exception as exc:
        return {"error": type(exc).__name__}


async def verify_in_browser(
    ep: DeploymentEndpoint, obs: ProbeObservation, cls: ClassificationResult
) -> ClassificationResult:
    if ep.platform == "streamlit":
        return await verify_streamlit(ep.url, obs)
    if ep.platform == "huggingface":
        target = space_url(obs.platform_api_data.get("host"))
        if not target:
            return cls
        cls.evidence.update(app_url=target, wrapper_http_status=obs.http_status)
        return await verify_page(target, obs, cls)
    return await verify_page(ep.url, obs, cls)


async def verify_streamlit(url: str, obs: ProbeObservation) -> ClassificationResult:
    result = await _browse(url, "streamlit_default")
    if result.get("sleep_screen_detected"):
        state, marker = ApplicationState.SLEEPING, "sleep_screen"
    elif result.get("runtime_error"):
        state, marker = ApplicationState.DOWN, "runtime_error"
    elif result.get("rendered_ok") and not result.get("error"):
        state, marker = ApplicationState.HEALTHY, "visible_widget"
    else:
        state, marker = ApplicationState.UNKNOWN, "browser_unverified"
    return _browser_verdict(state, marker, result, {"http_status": obs.http_status})


async def verify_page(
    url: str, obs: ProbeObservation, cls: ClassificationResult
) -> ClassificationResult:
    """Reconcile an HTTP success with what a visitor actually sees."""
    result = await _browse(url, "page_ready")
    if result.get("sleep_screen_detected"):
        state, marker = ApplicationState.SLEEPING, "sleep_screen"
    elif result.get("runtime_error") or (result.get("app_http_status") or 0) >= 500:
        state, marker = ApplicationState.DOWN, "runtime_error"
    elif result.get("rendered_ok") and not result.get("error"):
        state, marker = ApplicationState.HEALTHY, "page_rendered"
    elif result.get("page_state") == "error_page":
        state, marker = ApplicationState.DOWN, "error_page"
    elif result.get("page_state") == "starting":
        state, marker = ApplicationState.WAKING, "starting_page"
    elif result.get("page_state") == "blank":
        state, marker = ApplicationState.DEGRADED, "blank_page"
    else:
        state, marker = ApplicationState.UNKNOWN, "browser_unverified"
    return _browser_verdict(state, marker, result, cls.evidence)


def _browser_verdict(
    state: ApplicationState, marker: str, result: dict, evidence: dict
) -> ClassificationResult:
    if state == ApplicationState.HEALTHY and (
        result.get("page_errors") or result.get("api_errors")
    ):
        state, marker = ApplicationState.DEGRADED, "browser_runtime_errors"
    if state == ApplicationState.HEALTHY and (
        result.get("network_errors") or result.get("pending_requests")
    ):
        state, marker = ApplicationState.UNKNOWN, "network_unverified"
    if result.get("asset_failures") and state not in {
        ApplicationState.DOWN,
        ApplicationState.SLEEPING,
        ApplicationState.WAKING,
    }:
        if result.get("missing_assets"):
            state, marker = ApplicationState.DEGRADED, "asset_missing"
        else:
            state, marker = ApplicationState.UNKNOWN, "asset_load_failed"
    browser = {
        **{
            key: result[key]
            for key in (
                "avatar_404",
                "analytics_errors",
                "request_errors",
                "cancelled",
                "missing_assets",
                "open_status_polls",
                "pending_requests",
                "network_errors",
                "platform_event_403",
                "framework",
                "dependencies",
                "asset_failures",
                "attempts",
                "app_http_status",
            )
            if key in result
        },
        "rendered_ok": result.get("rendered_ok"),
        "browser_failed": bool(result.get("error")),
        "api_errors": result.get("api_errors", 0),
        "anonymous_profile_404": result.get("anonymous_profile_404", 0),
        "page_errors": result.get("page_errors", 0),
        "marker": marker,
        "duration_ms": result.get("duration_ms"),
        "console_errors": len(result.get("console_errors") or []),
    }
    verdict = {**evidence, "browser": browser}
    if state == ApplicationState.HEALTHY:
        verdict["verification"] = "browser"
    return ClassificationResult(
        state,
        0.4
        if state == ApplicationState.UNKNOWN
        else 0.65
        if marker == "browser_runtime_errors"
        else 0.96,
        verdict,
    )


async def verify_render(
    ep: DeploymentEndpoint,
    client: httpx.AsyncClient,
    obs: ProbeObservation,
    cls: ClassificationResult,
) -> tuple[ProbeObservation, ClassificationResult]:
    """Follow one cold start until it settles, a real failure shows, or the budget ends.

    Render can answer instantly with a "starting" page or hold the request open, so the
    limit is elapsed time and not a fixed pair of retries.
    """
    clock = asyncio.get_running_loop().time
    started = clock()
    deadline = started + COLD_START_BUDGET_SECONDS
    initial_ms = obs.total_response_ms or 0.0
    attempts = [cls.state.value]
    delay = 2.0
    for _ in range(COLD_START_MAX_PROBES):
        remaining = deadline - clock() - delay
        if remaining < 5:
            attempts.append("TIME_BUDGET_EXHAUSTED")
            break
        await asyncio.sleep(delay)
        obs, cls = await probe_endpoint(
            ep.url, ep.platform, ep.expected_status, client, timeout_seconds=min(55.0, remaining)
        )
        attempts.append(cls.state.value)
        if not is_cold_start(cls):
            break
        delay = min(delay * 2, 20.0)
    evidence = dict(cls.evidence)
    if cls.state == ApplicationState.WAKING:
        cls = ClassificationResult(
            ApplicationState.UNKNOWN, 0.4, {"reason": "cold_start_unverified"}
        )
    elif cls.state == ApplicationState.HEALTHY:
        evidence["cold_start_ms"] = round(initial_ms + (clock() - started) * 1000.0, 2)
        cls = ClassificationResult(cls.state, cls.confidence, evidence)
    cls.evidence["attempts"] = attempts
    return obs, cls
