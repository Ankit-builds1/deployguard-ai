"""Unit tests for platform adapters and state classification."""

from deployguard.adapters import ProbeObservation, get_adapter
from deployguard.database.models import ApplicationState


def test_streamlit_sleep_detection():
    adapter = get_adapter("streamlit")
    obs = ProbeObservation(
        url="https://example.streamlit.app/",
        platform="streamlit",
        http_status=200,
        dns_resolved=True,
        body_snippet="<html>Zzz This app has gone to sleep. Yes, get this app back up!</html>",
    )
    res = adapter.classify(obs)
    assert res.state == ApplicationState.SLEEPING
    assert res.confidence >= 0.9
    assert res.recommended_recovery == "playwright_wake_button"


def test_render_503_waking_vs_down():
    adapter = get_adapter("render")
    waking_obs = ProbeObservation(
        url="https://svc.onrender.com/",
        platform="render",
        http_status=503,
        dns_resolved=True,
        body_snippet="Render is waking up your service, loading...",
    )
    assert adapter.classify(waking_obs).state == ApplicationState.WAKING

    down_obs = ProbeObservation(
        url="https://svc.onrender.com/",
        platform="render",
        http_status=500,
        dns_resolved=True,
        body_snippet="Internal Server Error",
    )
    assert adapter.classify(down_obs).state == ApplicationState.DOWN


def test_huggingface_api_stages():
    adapter = get_adapter("huggingface")
    for stage, expected in [
        ("RUNNING", ApplicationState.HEALTHY),
        ("SLEEPING", ApplicationState.SLEEPING),
        ("BUILDING", ApplicationState.WAKING),
        ("PAUSED", ApplicationState.MAINTENANCE),
        ("RUNTIME_ERROR", ApplicationState.DOWN),
    ]:
        obs = ProbeObservation(
            url="https://huggingface.co/spaces/a/b",
            platform="huggingface",
            http_status=200,
            dns_resolved=True,
            platform_api_data={"stage": stage},
        )
        assert adapter.classify(obs).state == expected


def test_rate_limit_and_auth_common_classification():
    adapter = get_adapter("vercel")
    rate_obs = ProbeObservation(
        url="https://app.vercel.app/",
        platform="vercel",
        http_status=429,
        dns_resolved=True,
        headers={"retry-after": "60"},
    )
    assert adapter.classify(rate_obs).state == ApplicationState.RATE_LIMITED

    auth_obs = ProbeObservation(
        url="https://app.vercel.app/",
        platform="vercel",
        http_status=401,
        dns_resolved=True,
    )
    assert adapter.classify(auth_obs).state == ApplicationState.AUTH_REQUIRED
