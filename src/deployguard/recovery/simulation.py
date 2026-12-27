"""Offline failure drills. They use invented responses and never touch an app or the database."""

from typing import Any

from deployguard.adapters import ProbeObservation, get_adapter
from deployguard.adapters.huggingface import HuggingFaceSpacesAdapter
from deployguard.database.models import DeploymentEndpoint, HealthCheck, PlatformPolicy
from deployguard.monitoring.http_checker import is_cold_start, needs_browser
from deployguard.recovery.readiness import decide

URLS = {
    "render": "https://drill.onrender.com/",
    "streamlit": "https://drill.streamlit.app/",
    "vercel": "https://drill.vercel.app/",
    "huggingface": "https://huggingface.co/spaces/drill/app",
}
SPACE = {"stage": "SLEEPING", "id": "drill/app", "host": "https://drill-app.hf.space"}
SCENARIOS: dict[str, tuple[str, dict[str, Any], str, bool]] = {
    # name: platform, observation, expected state, wake expected
    "http_500": ("vercel", {"http_status": 500}, "DOWN", False),
    "http_404": ("vercel", {"http_status": 404}, "DOWN", False),
    "cold_start_timeout": ("render", {"timed_out": True}, "WAKING", False),
    "rate_limited": ("render", {"http_status": 429}, "RATE_LIMITED", False),
    "tls_failure": ("vercel", {"http_status": 200, "tls_valid": False}, "DOWN", False),
    "login_required": ("vercel", {"http_status": 401}, "AUTH_REQUIRED", False),
    "dns_failure": ("render", {"dns_resolved": False}, "DOWN", False),
    "streamlit_asleep": (
        "streamlit",
        {"http_status": 200, "body_snippet": "This app has gone to sleep"},
        "SLEEPING",
        True,
    ),
    "streamlit_http_200_only": ("streamlit", {"http_status": 200}, "UNKNOWN", False),
    "free_space_asleep": (
        "huggingface",
        {"http_status": 200, "platform_api_data": {**SPACE, "requested": "cpu-basic"}},
        "SLEEPING",
        True,
    ),
    "paid_space_asleep": (
        "huggingface",
        {"http_status": 200, "platform_api_data": {**SPACE, "requested": "t4-small"}},
        "SLEEPING",
        False,
    ),
    "space_crashed": (
        "huggingface",
        {"http_status": 200, "platform_api_data": {**SPACE, "stage": "RUNTIME_ERROR"}},
        "DOWN",
        False,
    ),
}


def run_drill(name: str) -> dict[str, Any]:
    platform, fields, expected, wake_expected = SCENARIOS[name]
    obs = ProbeObservation(URLS[platform], platform, **{"dns_resolved": True, **fields})
    adapter = get_adapter(platform)
    verdict = adapter.classify(obs)
    ep = DeploymentEndpoint(
        id=0,
        url=URLS[platform],
        platform=platform,
        enabled=True,
        approved=True,
        browser_check_enabled=not isinstance(adapter, HuggingFaceSpacesAdapter),
    )
    check = HealthCheck(
        classified_state=verdict.state.value, evidence=verdict.evidence, tls_valid=obs.tls_valid
    )
    policy = PlatformPolicy(
        platform=platform, supported_recovery_methods=adapter.supported_recovery_actions()
    )
    decision = decide(ep, check, policy, registered=True)
    return {
        "scenario": name,
        "platform": platform,
        "state": verdict.state.value,
        "next_step": "follow_cold_start"
        if platform == "render" and is_cold_start(verdict)
        else "open_in_browser"
        if needs_browser(ep, verdict)
        else "record",
        "wake_allowed": decision.allowed,
        "wake_reason": decision.reason,
        "passed": verdict.state.value == expected and decision.allowed == wake_expected,
    }


def run_drills(scenario: str = "all") -> dict[str, Any]:
    if scenario != "all" and scenario not in SCENARIOS:
        return {"error": f"Unknown scenario '{scenario}'", "scenarios": sorted(SCENARIOS)}
    results = [run_drill(name) for name in (SCENARIOS if scenario == "all" else [scenario])]
    return {
        "passed": sum(r["passed"] for r in results),
        "total": len(results),
        "results": results,
        "note": "Offline drill of classification and wake policy. No app was contacted.",
    }
