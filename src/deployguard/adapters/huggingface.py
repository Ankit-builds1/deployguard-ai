"""Hugging Face Spaces platform adapter."""

from deployguard.adapters.base import BasePlatformAdapter, ClassificationResult, ProbeObservation
from deployguard.database.models import ApplicationState


class HuggingFaceSpacesAdapter(BasePlatformAdapter):
    """Adapter for Hugging Face Spaces using runtime API stages when available."""

    platform_name = "huggingface"
    keep_alive_permitted = False

    def supported_recovery_actions(self) -> list[str]:
        return ["permitted_http_warmup", "recheck_readiness"]

    def classify(self, obs: ProbeObservation) -> ClassificationResult:
        common = self.common_classify(obs)
        if common is not None:
            return common

        stage = str(obs.platform_api_data.get("stage", "")).upper()
        if stage:
            if stage in {"RUNNING", "RUNNING_BUILDING"}:
                return ClassificationResult(
                    state=ApplicationState.HEALTHY,
                    confidence=0.98,
                    evidence={"hf_stage": stage, "http_status": obs.http_status},
                )
            if stage in {"SLEEPING"}:
                return ClassificationResult(
                    state=ApplicationState.SLEEPING,
                    confidence=0.98,
                    evidence={
                        "hf_stage": stage,
                        "http_status": obs.http_status,
                        "hardware": obs.platform_api_data.get("hardware"),
                        "requested": obs.platform_api_data.get("requested"),
                        "space": obs.platform_api_data.get("id"),
                        "host": obs.platform_api_data.get("host"),
                    },
                    recommended_recovery="permitted_http_warmup",
                )
            if stage in {"BUILDING", "APP_STARTING"}:
                return ClassificationResult(
                    state=ApplicationState.WAKING,
                    confidence=0.95,
                    evidence={"hf_stage": stage, "http_status": obs.http_status},
                    recommended_recovery="recheck_readiness",
                )
            if stage in {"PAUSED"}:
                return ClassificationResult(
                    state=ApplicationState.MAINTENANCE,
                    confidence=0.95,
                    evidence={
                        "hf_stage": stage,
                        "http_status": obs.http_status,
                        "hardware": obs.platform_api_data.get("hardware"),
                        "requested": obs.platform_api_data.get("requested"),
                        "space": obs.platform_api_data.get("id"),
                        "host": obs.platform_api_data.get("host"),
                    },
                    recommended_recovery="permitted_http_warmup",
                )
            if stage in {"RUNTIME_ERROR", "BUILD_ERROR", "CONFIG_ERROR", "NO_APP_FILE"}:
                return ClassificationResult(
                    state=ApplicationState.DOWN,
                    confidence=0.96,
                    evidence={"hf_stage": stage, "http_status": obs.http_status},
                    recommended_recovery="escalate_incident",
                )

        body = obs.body_snippet.lower()
        if "space is sleeping" in body or "sleeping" in body and "huggingface" in body:
            return ClassificationResult(
                state=ApplicationState.SLEEPING,
                confidence=0.85,
                evidence={"http_status": obs.http_status, "marker": "hf_sleeping_html"},
                recommended_recovery="recheck_readiness",
            )

        if obs.http_status == obs.expected_status:
            return ClassificationResult(
                state=ApplicationState.UNKNOWN,
                confidence=0.4,
                evidence={
                    "http_status": obs.http_status,
                    "total_response_ms": obs.total_response_ms,
                },
            )

        return ClassificationResult(
            state=ApplicationState.DOWN
            if (obs.http_status or 0) >= 500
            else ApplicationState.DEGRADED,
            confidence=0.75,
            evidence={"http_status": obs.http_status, "error": obs.error_message},
        )
