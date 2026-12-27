"""Streamlit Community Cloud platform adapter."""

from deployguard.adapters.base import BasePlatformAdapter, ClassificationResult, ProbeObservation
from deployguard.database.models import ApplicationState


class StreamlitAdapter(BasePlatformAdapter):
    """Adapter for Streamlit Community Cloud apps."""

    platform_name = "streamlit"
    keep_alive_permitted = False

    def supported_recovery_actions(self) -> list[str]:
        return ["playwright_wake_button", "recheck_readiness"]

    def classify(self, obs: ProbeObservation) -> ClassificationResult:
        common = self.common_classify(obs)
        if common is not None:
            return common

        body = obs.body_snippet.lower()

        if "this app has gone to sleep" in body or "yes, get this app back up" in body:
            return ClassificationResult(
                state=ApplicationState.SLEEPING,
                confidence=0.96,
                evidence={"http_status": obs.http_status, "marker": "streamlit_sleep_screen"},
                recommended_recovery="playwright_wake_button",
            )

        if "argh" in body and "error" in body or "modulenotfounderror" in body:
            return ClassificationResult(
                state=ApplicationState.DOWN,
                confidence=0.9,
                evidence={"http_status": obs.http_status, "marker": "streamlit_runtime_exception"},
                recommended_recovery="escalate_incident",
            )

        if obs.timed_out:
            return ClassificationResult(
                state=ApplicationState.DEGRADED,
                confidence=0.7,
                evidence={"reason": "http_timeout", "error": obs.error_message},
                recommended_recovery="recheck_readiness",
            )

        if obs.http_status == obs.expected_status:
            return ClassificationResult(
                state=ApplicationState.UNKNOWN,
                confidence=0.4,
                evidence={"http_status": obs.http_status, "reason": "browser_required"},
            )

        if obs.http_status in {502, 503, 504}:
            return ClassificationResult(
                state=ApplicationState.DOWN,
                confidence=0.82,
                evidence={"http_status": obs.http_status},
                recommended_recovery="recheck_readiness",
            )

        return ClassificationResult(
            state=ApplicationState.UNKNOWN,
            confidence=0.5,
            evidence={"http_status": obs.http_status, "error": obs.error_message},
        )
