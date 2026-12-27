"""Render platform adapter."""

from deployguard.adapters.base import BasePlatformAdapter, ClassificationResult, ProbeObservation
from deployguard.database.models import ApplicationState

SLOW_SUCCESS = "high_latency_or_cold_start_completed"


class RenderAdapter(BasePlatformAdapter):
    """Adapter for Render free & paid web services."""

    platform_name = "render"
    keep_alive_permitted = False

    def supported_recovery_actions(self) -> list[str]:
        return ["permitted_http_warmup", "recheck_readiness"]

    def classify(self, obs: ProbeObservation) -> ClassificationResult:
        common = self.common_classify(obs)
        if common is not None:
            return common

        body = obs.body_snippet.lower()
        x_render_origin = obs.headers.get("x-render-origin-server", "")

        if "service suspended" in body or "quota" in body:
            return ClassificationResult(
                state=ApplicationState.QUOTA_EXHAUSTED,
                confidence=0.9,
                evidence={"http_status": obs.http_status, "marker": "render_suspended_or_quota"},
                recommended_recovery="escalate_incident",
            )

        if obs.timed_out:
            return ClassificationResult(
                state=ApplicationState.WAKING,
                confidence=0.72,
                evidence={
                    "reason": "timeout_possible_cold_start",
                    "total_response_ms": obs.total_response_ms,
                    "x_render_origin_server": x_render_origin,
                },
                recommended_recovery="recheck_readiness",
            )

        if (
            "render" in body
            and obs.http_status in {200, 502, 503}
            and (
                "waking up" in body
                or "service is starting" in body
                or "loading your service" in body
                or (
                    obs.http_status != 200
                    and ("waking" in body or "starting" in body or "loading" in body)
                )
            )
        ):
            return ClassificationResult(
                state=ApplicationState.WAKING,
                confidence=0.88,
                evidence={"http_status": obs.http_status, "marker": "render_waking_page"},
                recommended_recovery="recheck_readiness",
            )
        if obs.http_status in {502, 503}:
            return ClassificationResult(
                state=ApplicationState.DOWN,
                confidence=0.82,
                evidence={"http_status": obs.http_status, "marker": "render_5xx"},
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
                        "note": SLOW_SUCCESS,
                    },
                )
            return ClassificationResult(
                state=ApplicationState.HEALTHY,
                confidence=0.97,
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
            recommended_recovery="recheck_readiness",
        )
