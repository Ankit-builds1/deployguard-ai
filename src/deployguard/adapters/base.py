"""Base interface and shared data structures for platform-specific adapters."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from deployguard.database.models import ApplicationState


@dataclass
class ProbeObservation:
    """Raw HTTP/network/API observation collected during a health check."""

    url: str
    platform: str
    expected_status: int = 200
    http_status: int | None = None
    dns_resolved: bool = False
    connect_latency_ms: float | None = None
    ttfb_ms: float | None = None
    total_response_ms: float | None = None
    redirect_chain: list[str] = field(default_factory=list)
    tls_valid: bool | None = None
    tls_days_remaining: int | None = None
    headers: dict[str, str] = field(default_factory=dict)
    body_snippet: str = ""
    error_message: str | None = None
    timed_out: bool = False
    network_failure: bool = False
    platform_api_data: dict[str, Any] = field(default_factory=dict)


@dataclass
class ClassificationResult:
    """Evidence-backed state classification produced by a platform adapter."""

    state: ApplicationState
    confidence: float
    evidence: dict[str, Any]
    recommended_recovery: str | None = None


class BasePlatformAdapter(ABC):
    """Abstract base class for hosting platform adapters."""

    platform_name: str = "generic"
    keep_alive_permitted: bool = False

    @abstractmethod
    def classify(self, obs: ProbeObservation) -> ClassificationResult:
        """Classify application state using platform-specific evidence."""

    def supported_recovery_actions(self) -> list[str]:
        return ["recheck_readiness"]

    def common_classify(self, obs: ProbeObservation) -> ClassificationResult | None:
        """Shared deterministic classification for network, TLS, auth, and rate-limit signals."""
        if not obs.dns_resolved:
            return ClassificationResult(
                state=ApplicationState.DOWN,
                confidence=0.95,
                evidence={"reason": "dns_resolution_failed", "error": obs.error_message},
                recommended_recovery="escalate_incident",
            )
        if obs.tls_valid is False:
            return ClassificationResult(
                state=ApplicationState.DOWN,
                confidence=0.95,
                evidence={"reason": "tls_certificate_invalid", "error": obs.error_message},
                recommended_recovery="escalate_incident",
            )
        if obs.http_status == 429:
            return ClassificationResult(
                state=ApplicationState.RATE_LIMITED,
                confidence=0.98,
                evidence={
                    "http_status": 429,
                    "retry_after": obs.headers.get("retry-after"),
                    "render_routing": obs.headers.get("x-render-routing"),
                },
                recommended_recovery="backoff_and_recheck",
            )
        if obs.http_status in {401, 403}:
            return ClassificationResult(
                state=ApplicationState.AUTH_REQUIRED,
                confidence=0.9,
                evidence={"http_status": obs.http_status},
                recommended_recovery=None,
            )
        return None
