"""GitHub Pages platform adapter."""

from deployguard.adapters.base import BasePlatformAdapter, ClassificationResult, ProbeObservation
from deployguard.database.models import ApplicationState


class GitHubPagesAdapter(BasePlatformAdapter):
    """Adapter for GitHub Pages static sites."""

    platform_name = "github_pages"
    keep_alive_permitted = False

    def supported_recovery_actions(self) -> list[str]:
        return ["transient_retry", "recheck_readiness"]

    def classify(self, obs: ProbeObservation) -> ClassificationResult:
        common = self.common_classify(obs)
        if common is not None:
            return common

        if obs.http_status == 404:
            return ClassificationResult(
                state=ApplicationState.DOWN,
                confidence=0.97,
                evidence={"http_status": 404, "marker": "github_pages_404"},
                recommended_recovery="escalate_incident",
            )

        if obs.http_status == obs.expected_status:
            return ClassificationResult(
                state=ApplicationState.HEALTHY,
                confidence=0.98,
                evidence={
                    "http_status": obs.http_status,
                    "total_response_ms": obs.total_response_ms,
                },
            )

        return ClassificationResult(
            state=ApplicationState.DEGRADED if obs.timed_out else ApplicationState.DOWN,
            confidence=0.85,
            evidence={"http_status": obs.http_status, "error": obs.error_message},
        )
