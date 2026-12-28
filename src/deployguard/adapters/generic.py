"""Generic HTTP platform adapter."""

from deployguard.adapters.base import BasePlatformAdapter, ClassificationResult, ProbeObservation
from deployguard.database.models import ApplicationState


class GenericHTTPAdapter(BasePlatformAdapter):
    """Fallback adapter for generic HTTP/HTTPS applications."""

    platform_name = "generic"
    keep_alive_permitted = False

    def classify(self, obs: ProbeObservation) -> ClassificationResult:
        common = self.common_classify(obs)
        if common is not None:
            return common

        if obs.timed_out:
            return ClassificationResult(
                state=ApplicationState.UNKNOWN,
                confidence=0.25,
                evidence={"reason": "timeout_unverified", "error": obs.error_message},
                recommended_recovery="transient_retry",
            )

        if obs.http_status == obs.expected_status:
            if obs.total_response_ms and obs.total_response_ms > 8000:
                return ClassificationResult(
                    state=ApplicationState.DEGRADED,
                    confidence=0.85,
                    evidence={
                        "http_status": obs.http_status,
                        "total_response_ms": obs.total_response_ms,
                    },
                )
            return ClassificationResult(
                state=ApplicationState.HEALTHY,
                confidence=0.95,
                evidence={
                    "http_status": obs.http_status,
                    "total_response_ms": obs.total_response_ms,
                },
            )

        return ClassificationResult(
            state=ApplicationState.DOWN
            if (obs.http_status or 0) >= 500
            else ApplicationState.DEGRADED,
            confidence=0.8,
            evidence={"http_status": obs.http_status, "error": obs.error_message},
        )
