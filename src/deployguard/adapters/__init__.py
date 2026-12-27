"""Platform adapter registry."""

from deployguard.adapters.base import BasePlatformAdapter, ClassificationResult, ProbeObservation
from deployguard.adapters.generic import GenericHTTPAdapter
from deployguard.adapters.github_pages import GitHubPagesAdapter
from deployguard.adapters.huggingface import HuggingFaceSpacesAdapter
from deployguard.adapters.render import RenderAdapter
from deployguard.adapters.streamlit import StreamlitAdapter
from deployguard.adapters.vercel import VercelAdapter

_ADAPTERS: dict[str, BasePlatformAdapter] = {
    "render": RenderAdapter(),
    "streamlit": StreamlitAdapter(),
    "huggingface": HuggingFaceSpacesAdapter(),
    "vercel": VercelAdapter(),
    "github_pages": GitHubPagesAdapter(),
    "generic": GenericHTTPAdapter(),
}


def get_adapter(platform: str) -> BasePlatformAdapter:
    """Return the adapter for a given platform key, falling back to generic."""
    return _ADAPTERS.get(platform.lower(), _ADAPTERS["generic"])


__all__ = [
    "BasePlatformAdapter",
    "ClassificationResult",
    "ProbeObservation",
    "get_adapter",
]
