"""Vercel platform adapter."""

from deployguard.adapters.base import BasePlatformAdapter, ClassificationResult, ProbeObservation
from deployguard.database.models import ApplicationState


class VercelAdapter(BasePlatformAdapter):
    """Adapter for Vercel frontend and serverless deployments."""

    platform_name = "vercel"
    keep_alive_permitted = False

    def supported_recovery_actions(self) -> list[str]:
        return ["transient_retry", "recheck_readiness"]

    def classify(self, obs: ProbeObservation) -> ClassificationResult:
        common = self.common_classify(obs)
        if common is not None:
            return common

        body = obs.body_snippet.lower()
        vercel_error = obs.headers.get("x-vercel-error", "")

        if obs.http_status == 404 or "deployment_not_found" in body or vercel_error == "NOT_FOUND":
            return ClassificationResult(
                state=ApplicationState.DOWN,
                confidence=0.95,
                evidence={"http_status": obs.http_status, "x_vercel_error": vercel_error},
                recommended_recovery="escalate_incident",
            )

        if obs.http_status == 402 or "payment required" in body:
            return ClassificationResult(
                state=ApplicationState.QUOTA_EXHAUSTED,
                confidence=0.95,
                evidence={"http_status": obs.http_status},
                recommended_recovery="escalate_incident",
            )

        if obs.http_status == obs.expected_status:
            if obs.total_response_ms and obs.total_response_ms > 5000:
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
                confidence=0.98,
                evidence={
                    "http_status": obs.http_status,
                    "total_response_ms": obs.total_response_ms,
                    "x_vercel_cache": obs.headers.get("x-vercel-cache"),
                },
            )

        return ClassificationResult(
            state=ApplicationState.DOWN
            if (obs.http_status or 0) >= 500
            else ApplicationState.DEGRADED,
            confidence=0.85,
            evidence={"http_status": obs.http_status, "x_vercel_error": vercel_error},
            recommended_recovery="transient_retry",
        )
