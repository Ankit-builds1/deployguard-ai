"""Unit tests for deterministic diagnosis, anomaly detection, and scheduler backoff."""

import pytest

from deployguard.intelligence.anomaly import detect_latency_anomalies
from deployguard.intelligence.providers import diagnose_with_fallback
from deployguard.scheduler.service import compute_backoff_seconds


@pytest.mark.asyncio
async def test_deterministic_diagnosis_fallback():
    report = await diagnose_with_fallback(
        {
            "platform": "streamlit",
            "state": "SLEEPING",
            "http_status": 200,
            "evidence": {"marker": "streamlit_sleep_screen"},
        }
    )
    assert report.provider_used == "deterministic"
    assert len(report.observed_facts) >= 3
    assert len(report.recommended_actions) >= 1


def test_anomaly_detection_mad_and_isolation_forest():
    # Insufficient samples
    small = detect_latency_anomalies([100.0, 110.0])
    assert small["sufficient_data"] is False

    # Normal baseline + spike at index 0 (newest)
    samples = [2500.0] + [120.0, 125.0, 118.0, 122.0, 119.0] * 4
    res = detect_latency_anomalies(samples)
    assert res["sufficient_data"] is True
    assert res["is_anomaly"] is True
    assert res["risk_level"] == "high"
    assert "isolation_forest" in res["detector"]


def test_scheduler_backoff_bounds():
    b0 = compute_backoff_seconds(0, base=5.0, cap=60.0)
    b5 = compute_backoff_seconds(5, base=5.0, cap=60.0)
    assert 5.0 <= b0 <= 10.0
    assert 60.0 <= b5 <= 65.0
